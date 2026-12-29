#!/usr/bin/env node
/*
 * Dev-only UI Stage 1 browser checks:
 *   - deterministic fixture integrity (real coordinator/web API)
 *   - Stage 1A golden path (list / Needs you / Review / workspace / overview /
 *     nodes / settings / empty project / legacy fallback / theme+lang prefs)
 *   - server-authoritative + no-auto-decision assertions
 *   - axe-core on primary screens (gate: 0 critical/serious)
 *   - keyboard-only + IME smoke
 *   - layout/overflow/44px touch-target checks
 *   - Stage 1B wizard checks when the wizard selectors are present
 *
 * Writes .artifacts/ui/stage1/checks.json.
 * No app code is modified.
 */

import fs from "node:fs";
import path from "node:path";

import {
  EVIDENCE_DIR,
  approvalFromApi,
  axeScan,
  containsGoalJson,
  decisionPosts,
  environmentInfo,
  freezeClock,
  gitBaseline,
  loadTestBaseline,
  layoutAudit,
  launchBrowser,
  makeCheckRecorder,
  openActorPage,
  overviewFromApi,
  relPath,
  screenshot,
  settle,
  startFixture,
  storageAudit,
  storageFindings,
  taskFromApi,
  urlFor,
  visibleText,
  waitForConsole,
  waitForLegacy,
  writeJson,
  writeRequests,
} from "./lib/harness.mjs";
import {
  SELECTORS,
  STAGE_1A_SCREENS,
  STAGE_1B_SCREENS,
  EXPECTED_TITLES,
  screenQuery,
  waitForScreen,
} from "./lib/screens.mjs";
import {
  openProfileMenu,
  switchProject,
  chooseLanguage,
  chooseTheme,
} from "./lib/stage6a_nav.mjs";
import {
  WIZ,
  WIZARD_QUESTION_REQUIREMENT,
  WIZARD_REQUIREMENTS,
  fillRequirementAndCompile,
  ensureWizardStep4,
  openAdvancedJson,
  prepareWizardScreen,
  selectWizardHarness,
  showAdvancedWizard,
  waitWizardCompiled,
  waitWizardPanel,
  waitWizardStep1Ready,
  wizardStepNumber,
} from "./lib/wizard.mjs";

const ARGS = process.argv.slice(2);
const SKIP_AXE = ARGS.includes("--no-axe");
const SKIP_LAYOUT = ARGS.includes("--no-layout");
const STAGE = ARGS.includes("--stage") ? ARGS[ARGS.indexOf("--stage") + 1] || "all" : "all";
const ONLY = ARGS.includes("--only")
  ? new Set(
      String(ARGS[ARGS.indexOf("--only") + 1] || "")
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean)
    )
  : null;
// Stage 3A regression runs must not overwrite accepted Stage 1 evidence.
const OUT_PATH =
  ARGS.includes("--out") && ARGS[ARGS.indexOf("--out") + 1]
    ? path.resolve(ARGS[ARGS.indexOf("--out") + 1])
    : path.join(EVIDENCE_DIR, "checks.json");

const rec = makeCheckRecorder();
const axeResults = [];
const layoutResults = [];
const failedChecks = [];
const trackedDiags = [];
const commands = [];

async function runCheck(id, name, priority, fn) {
  if (ONLY && !ONLY.has(id)) return true;
  try {
    const details = await fn();
    rec.pass(id, name, details === undefined ? null : details);
    return true;
  } catch (error) {
    const message = String(error && error.message ? error.message : error);
    rec.fail(id, name, { error: message });
    failedChecks.push({ id, name, priority, error: message });
    return false;
  }
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

const fixture = await startFixture();
const state = fixture.state;
const baseline = gitBaseline();
const environment = environmentInfo();
const { browser, version: browserVersion } = await launchBrowser();
let resultsPayload = null;
let fatalError = null;

async function withPage(actor, options, fn) {
  const opened = await openActorPage(browser, state, actor, options);
  trackedDiags.push({ actor, diag: opened.diag });
  try {
    return await fn(opened.page, opened.diag, opened.context);
  } finally {
    await opened.context.close();
  }
}

async function goto(page, query) {
  await page.goto(urlFor(state, query), { waitUntil: "domcontentloaded" });
}

async function switchProjectViaMenu(page, project) {
  // Stage 8: #consoleProject moved into the profile/workspace menu.
  await switchProject(page, project);
  await page.waitForTimeout(350);
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleProfileMenu")?.open));
  if (open) {
    await page.keyboard.press("Escape");
    await page.waitForTimeout(250);
  }
}

async function revealReviewChangesForAudit(page) {
  // Stage 8: preview/choices moved into on-demand Review changes; the old
  // assertions still require the real preview content, so expand it.
  const toggle = page.locator("#consoleReviewChangesToggle");
  if (!(await toggle.count())) return;
  const hidden = await page.evaluate(() => document.querySelector("#consoleReviewChanges")?.hidden === true);
  if (hidden) {
    await toggle.first().click();
    await page.waitForFunction(
      () => document.querySelector("#consoleReviewChanges")?.hidden === false && Boolean(document.querySelector("#consoleApprovalPreview")),
      null,
      { timeout: 8000 }
    ).catch(() => {});
    await page.waitForTimeout(450);
  }
}

const taskPosts = (diag) =>
  diag.requests.filter(
    (request) => request.method === "POST" && new URL(request.url).pathname === "/api/v1/tasks"
  );
const compilePosts = (diag) =>
  diag.requests.filter(
    (request) =>
      request.method === "POST" &&
      new URL(request.url).pathname === "/api/v1/goals/compile"
  );

async function prepareScreenForAudit(page, screen, { lang }) {
  if (screen.view === "create") await showAdvancedWizard(page);
  if (screen.prepare === "offline-refresh") {
    await page.waitForFunction(
      () => document.querySelectorAll("[data-needs-row]").length === 3,
      { timeout: 20000 }
    );
    await page.waitForTimeout(350);
    await page.route("**/api/v1/**", (route) =>
      route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated offline refresh" }),
      })
    );
    await page.locator("#consoleRefresh").click();
  } else if (screen.prepare) {
    await prepareWizardScreen(page, screen, { lang });
  }
}

function viewportFor(name) {
  if (name === "390x844") return { name, width: 390, height: 844 };
  if (name === "1024x768") return { name, width: 1024, height: 768 };
  return { name: "1440x900", width: 1440, height: 900 };
}

function pageDiagErrors(diag) {
  return {
    pageErrors: diag.pageErrors,
    consoleErrors: diag.consoleErrors,
    requestFailures: diag.requestFailures.filter(
      (entry) => !/favicon|serviceWorker/i.test(entry.url)
    ),
    httpErrors: diag.httpErrors.filter((entry) => !/favicon/i.test(entry.url)),
  };
}

async function apiSummary(page) {
  const overview = await overviewFromApi(page, "P9");
  const empty = await overviewFromApi(page, "P10");
  const nodes = await page.evaluate(async () => {
    const response = await fetch("/api/v1/projects/P9/nodes", {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  });
  const tasks = await page.evaluate(async () => {
    const response = await fetch("/api/v1/tasks?projectId=P9&limit=50", {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  });
  const identity = await page.evaluate(async () => {
    const response = await fetch("/identity", {
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    return { status: response.status, body: await response.json().catch(() => null) };
  });
  return { overview, empty, nodes, tasks, identity };
}

try {
  /* ---------------------------------------------------------------------
   * A. Fixture integrity over the real coordinator/web API
   * ------------------------------------------------------------------- */
  commands.push("python3 quality/ui/run_fixture.py --check");
  commands.push("node quality/ui/run_checks.mjs");
  commands.push("node quality/ui/capture.mjs --with-1b");
  commands.push("node quality/ui/stress_coordinator_concurrency.mjs");
  commands.push("python3 -m unittest discover");
  commands.push("python3 -m unittest clients.web.tests.test_web");
  commands.push("node clients/web/tests/client_behavior.cjs");
  commands.push("node clients/web/tests/sw_behavior.cjs");
  commands.push("node clients/web/tests/console_behavior.mjs");
  commands.push("node clients/web/tests/wizard_behavior.mjs");
  commands.push("python3 -m unittest discover -s deploy/tests -p 'test_*.py'");
  commands.push("(cd examples/t42-target && python3 -m unittest discover -s tests -t .)");
  commands.push("npm --prefix quality/ui ci");

  await runCheck(
    "F01",
    "Fixture deterministic state: P9 7 tasks (2 DONE, 1 RUNNING, 1 QUEUED, 3 AWAITING_ACCEPTANCE), 3 pending approvals (quorum 1/2 partial), P10 empty",
    "P0",
    async () => {
      const summary = state.verification.overview;
      assert(summary.tasksTotal === 7, `tasksTotal=${summary.tasksTotal}`);
      assert(summary.byPhase.DONE === 2, `DONE=${summary.byPhase.DONE}`);
      assert(summary.byPhase.RUNNING === 1, `RUNNING=${summary.byPhase.RUNNING}`);
      assert(summary.byPhase.QUEUED === 1, `QUEUED=${summary.byPhase.QUEUED}`);
      assert(summary.byPhase.AWAITING_ACCEPTANCE === 3, `AWAITING=${summary.byPhase.AWAITING_ACCEPTANCE}`);
      assert(summary.pendingApprovals === 3, `pending=${summary.pendingApprovals}`);
      assert(summary.partiallyApproved === 1, `partial=${summary.partiallyApproved}`);
      assert(summary.makerCheckerRequired === 5, `maker=${summary.makerCheckerRequired}`);
      assert(summary.issueLinked === 1, `issueLinked=${summary.issueLinked}`);
      assert(state.verification.emptyOverview.tasksTotal === 0, "P10 not empty");
      assert(state.verification.emptyOverview.queue.length === 0, "P10 queue not empty");
      return { fixedNow: state.fixedNow, taskIds: Object.fromEntries(Object.entries(state.tasks).map(([k, v]) => [k, v.taskId])) };
    }
  );

  await runCheck(
    "F02",
    "Browser-visible API matches fixture: overview counts, queue ids, pending approval state, nodes N10 online / N3 offline, P10 empty",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page) => {
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        const summary = await apiSummary(page);
        assert(summary.identity.status === 200, `identity status ${summary.identity.status}`);
        assert(summary.identity.body.actor === "carol@example.com", JSON.stringify(summary.identity.body));
        assert(summary.identity.body.roles.includes("P9:approver"), JSON.stringify(summary.identity.body.roles));
        const overview = summary.overview.body;
        assert(overview.tasks.total === 7, `api tasks ${overview.tasks.total}`);
        assert(overview.approvals.pending === 3, `api pending ${overview.approvals.pending}`);
        assert(overview.approvals.partiallyApproved === 1, `api partial ${overview.approvals.partiallyApproved}`);
        assert(overview.queue.length === 3, `api queue ${overview.queue.length}`);
        assert(overview.tasks.issueLinked === 1, `api issueLinked ${overview.tasks.issueLinked}`);
        const nodeMap = Object.fromEntries(summary.nodes.body.nodes.map((item) => [item.nodeId, item]));
        assert(nodeMap.N10.online === true, `N10 online ${JSON.stringify(nodeMap.N10)}`);
        assert(nodeMap.N3.online === false, `N3 online ${JSON.stringify(nodeMap.N3)}`);
        const pendingApprovals = {};
        for (const key of ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial"]) {
          const approvalId = state.tasks[key].approvalId;
          const detail = await approvalFromApi(page, approvalId);
          assert(detail.status === 200, `approval ${approvalId} status ${detail.status}`);
          assert(detail.body.state === "PENDING", `approval ${approvalId} state ${detail.body.state}`);
          pendingApprovals[key] = {
            approvalId,
            state: detail.body.state,
            required: detail.body.requiredApprovals,
            decisions: detail.body.decisionCount,
            remaining: detail.body.approvalsRemaining,
            previewPath: detail.body.boundFacts?.preview?.files?.[0]?.path || null,
          };
        }
        assert(pendingApprovals.pendingQuorumPartial.decisions === 1, JSON.stringify(pendingApprovals));
        assert(pendingApprovals.pendingQuorumPartial.remaining === 1, JSON.stringify(pendingApprovals));
        assert(pendingApprovals.pendingMaker.previewPath === "web/index.html", JSON.stringify(pendingApprovals));
        return { pendingApprovals, apiUrl: state.coordinatorUrl };
      })
      .then(async (carolResult) => {
        const p10 = await withPage(
          "operator",
          { viewport: viewportFor("1440x900"), lang: "en", theme: "light" },
          async (page) => {
            await goto(page, { view: "needs", project: "P10", lang: "en", theme: "light" });
            await settle(page, { waitMs: 500 });
            const overview = await overviewFromApi(page, "P10");
            assert(overview.status === 200, `P10 overview ${overview.status}`);
            assert(overview.body.tasks.total === 0, `P10 tasks ${overview.body.tasks.total}`);
            assert(overview.body.approvals.pending === 0, `P10 pending ${overview.body.approvals.pending}`);
            assert(overview.body.queue.length === 0, `P10 queue ${overview.body.queue.length}`);
            return { status: overview.status, tasks: overview.body.tasks.total, queue: overview.body.queue.length };
          }
        );
        return { ...carolResult, p10 };
      })
    }
  );

  /* ---------------------------------------------------------------------
   * B. Stage 1A golden path
   * ------------------------------------------------------------------- */
  let needsApiBefore = null;
  await runCheck(
    "A01",
    "Console shell loads on Needs you: #consoleRoot visible, legacy hidden, 6 nav items + Advanced in profile menu, identity/roles, 3 pending rows with enriched titles and server queue ids",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 500 });
        const errors = pageDiagErrors(diag);
        assert(errors.pageErrors.length === 0, `pageErrors: ${JSON.stringify(errors.pageErrors)}`);
        assert(errors.consoleErrors.length === 0, `consoleErrors: ${JSON.stringify(errors.consoleErrors)}`);
        assert(errors.httpErrors.length === 0, `httpErrors: ${JSON.stringify(errors.httpErrors)}`);
        const shell = await page.evaluate(() => {
          const root = document.querySelector("#consoleRoot");
          const legacy = document.querySelector("#legacyShell");
          const legacyVisible = Boolean(
            legacy &&
              !legacy.hidden &&
              getComputedStyle(legacy).display !== "none" &&
              legacy.getBoundingClientRect().height > 0
          );
          const navs = Array.from(document.querySelectorAll(".ac-nav-item:not([data-mobile-nav])")).map(
            (node) => node.getAttribute("data-nav")
          );
          return {
            rootChildren: root ? root.children.length : 0,
            legacyVisible,
            navs,
            needsCount: (document.querySelector("#consoleNeedsCount") || {}).textContent || "",
            menuAdvanced: Boolean(document.querySelector("#consoleMenuAdvanced")),
            menuLegacy: Boolean(document.querySelector("#consoleLegacyLink")),
            identity: (document.querySelector("#consoleIdentity") || {}).textContent || "",
            pendingCount: (document.querySelector("#consolePendingIndicator") || {}).dataset?.count,
            pendingText: (document.querySelector("#consolePendingIndicator") || {}).textContent || "",
            navCounts: Object.fromEntries(
              Array.from(document.querySelectorAll("[data-nav-count]")).map((node) => [
                node.getAttribute("data-nav-count"),
                node.textContent.trim(),
              ])
            ),
            htmlLang: document.documentElement.lang,
            theme: document.documentElement.dataset.theme,
            title: document.title,
          };
        });
        assert(shell.rootChildren >= 2, `console root children ${shell.rootChildren}`);
        assert(shell.legacyVisible === false, "legacy shell must be hidden in console mode");
        for (const view of ["needs-you", "in-progress", "done", "overview", "nodes", "settings"]) {
          assert(shell.navs.includes(view), `missing nav ${view}; got ${shell.navs}`);
        }
        assert(shell.menuAdvanced, "Advanced/Developer menu entry missing after nav simplification");
        assert(shell.identity.includes("carol@example.com"), shell.identity);
        assert(shell.identity.includes("P9:approver"), shell.identity);
        assert(shell.pendingCount === "3", `pending count ${shell.pendingCount}`);
        assert(shell.needsCount.trim() === "3", `topbar needs count ${JSON.stringify(shell.needsCount)}`);
        assert(shell.navCounts.progress === "2", JSON.stringify(shell.navCounts));
        assert(shell.navCounts.done === "2", JSON.stringify(shell.navCounts));
        assert(shell.htmlLang === "en", `html lang ${shell.htmlLang}`);
        assert(shell.theme === "light", `theme ${shell.theme}`);
        const rows = await page.evaluate(() =>
          Array.from(document.querySelectorAll("[data-needs-row]")).map((row) => ({
            taskId: row.getAttribute("data-task-id"),
            approvalId: row.getAttribute("data-approval-id"),
            kind: row.getAttribute("data-kind"),
            state: row.getAttribute("data-state"),
            phase: row.getAttribute("data-phase"),
            title: (row.querySelector("[data-task-title]") || {}).textContent || "",
            text: row.innerText,
          }))
        );
        assert(rows.length === 3, `needs rows ${rows.length}`);
        const needsStructure = await page.evaluate(() => ({
          sections: Array.from(document.querySelectorAll("#consoleView [data-section]")).map((node) => node.getAttribute("data-section")),
          groupSections: document.querySelectorAll("#consoleView [data-group-section]").length,
          taskRows: document.querySelectorAll("#consoleView [data-task-row]").length,
          empties: document.querySelectorAll("#consoleView [data-empty]").length,
          ctaAll: (document.querySelector("#consoleViewAllTasks") || {}).innerText || "",
          ctaNavs: Array.from(document.querySelectorAll('#consoleView [data-section="needs-cta"] [data-nav]')).map((node) => node.getAttribute("data-nav")),
          approverToggle: (() => {
            const button = document.querySelector('#consoleView [data-section="needs-cta"] [data-action="toggle-approver-queue"]');
            return button ? { text: button.innerText.trim(), pressed: button.getAttribute("aria-pressed") } : null;
          })(),
        }));
        assert(needsStructure.groupSections === 0, `Needs view duplicates task groups: ${JSON.stringify(needsStructure)}`);
        assert(needsStructure.taskRows === 0, `Needs view duplicates task rows: ${JSON.stringify(needsStructure)}`);
        assert(needsStructure.empties === 0, `Needs view has empty blocks while populated: ${JSON.stringify(needsStructure)}`);
        assert(needsStructure.sections.includes("needs") && needsStructure.sections.includes("needs-cta"), JSON.stringify(needsStructure.sections));
        assert(/View all tasks/i.test(needsStructure.ctaAll) && /7/.test(needsStructure.ctaAll), `CTA all-tasks: ${needsStructure.ctaAll}`);
        assert(needsStructure.ctaNavs.includes("in-progress") && needsStructure.ctaNavs.includes("done"), JSON.stringify(needsStructure.ctaNavs));
        assert(needsStructure.approverToggle && needsStructure.approverToggle.pressed === "true", JSON.stringify(needsStructure.approverToggle));
        const expected = state.verification.overview.queueForCarol;
        const expectedByApproval = Object.fromEntries(expected.map((item) => [item.approvalId, item]));
        assert(
          JSON.stringify(rows.map((row) => row.approvalId).sort()) ===
            JSON.stringify(Object.keys(expectedByApproval).sort()),
          `row approvals ${JSON.stringify(rows.map((row) => row.approvalId))}`
        );
        for (const row of rows) {
          const exp = expectedByApproval[row.approvalId];
          assert(row.taskId === exp.taskId, `taskId mismatch ${row.approvalId}`);
          assert(row.state === "PENDING", `state ${row.state}`);
          assert(row.kind === "FINAL", `kind ${row.kind}`);
        }
        const partialRow = rows.find((row) => row.approvalId === state.tasks.pendingQuorumPartial.approvalId);
        assert(partialRow.text.includes("1/2"), `partial row missing 1/2: ${partialRow.text}`);
        assert(/partially approved/i.test(partialRow.text), `partial row missing partial label: ${partialRow.text}`);
        assert(rows.some((row) => row.title === "Correct timeline query boundary"), JSON.stringify(rows.map((r) => r.title)));
        const goalJson = containsGoalJson(await visibleText(page));
        assert(goalJson.length === 0, `Goal JSON leaked into Needs view: ${JSON.stringify(goalJson)}`);
        const writes = writeRequests(diag);
        assert(writes.length === 0, `read-only Needs view wrote API: ${JSON.stringify(writes)}`);
        needsApiBefore = (await overviewFromApi(page, "P9")).body;
        return {
          rows: rows.map((row) => ({ taskId: row.taskId, approvalId: row.approvalId, title: row.title })),
          needsStructure,
        };
      });
    }
  );

  await runCheck(
    "A02",
    "Review on a pending quorum approval opens the native workspace (task+approval), shows approval detail, preview and server choices, does NOT auto-decide, and Escape returns to Needs you",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        const target = state.tasks.pendingQuorumPartial;
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        const approvalBefore = await approvalFromApi(page, target.approvalId);
        assert(approvalBefore.body.state === "PENDING", `before state ${approvalBefore.body.state}`);
        const decisionsBefore = approvalBefore.body.decisionCount;
        await page.locator(SELECTORS.reviewNeeds(target.approvalId)).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await page.waitForFunction(
          (approvalId) => {
            const detail = document.querySelector("#consoleApprovalDetail");
            const preview = document.querySelector("#consoleApprovalPreview");
            return Boolean(
              detail &&
                detail.getAttribute("data-approval-id") === approvalId &&
                detail.getAttribute("data-state") === "PENDING" &&
                preview &&
                ["ok", "none", "malformed"].includes(preview.getAttribute("data-preview-state") || "")
            );
          },
          target.approvalId,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 600 });
        // Stage 8: preview sits inside on-demand Review changes; expand it first.
        await revealReviewChangesForAudit(page);
        // Stage 6A: preview is a collapsed disclosure; expand it to verify the
        // preview content as before (collapsed-by-default is asserted by S6A).
        if (await page.locator("#consoleApprovalPreviewSummary").count()) {
          const open = await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open));
          if (!open) {
            await page.locator("#consoleApprovalPreviewSummary").click();
            await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open), null, { timeout: 8000 }).catch(() => {});
            await page.waitForTimeout(350);
          }
        }
        const info = await page.evaluate(() => {
          const q = (selector) => document.querySelector(selector);
          const visible = (el) =>
            Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          const rect = (selector) => {
            const el = q(selector);
            if (!el) return null;
            const box = el.getBoundingClientRect();
            return { y: Math.round(box.y), height: Math.round(box.height), visible: box.height > 0 };
          };
          const detail = q("#consoleApprovalDetail");
          const preview = q("#consoleApprovalPreview");
          const choices = Array.from(document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]')).map((button) => ({
            choice: button.getAttribute("data-choice") || "",
            disabled: button.disabled === true || button.getAttribute("aria-disabled") === "true",
            text: (button.innerText || button.textContent || "").trim(),
          }));
          const legacyRead = ["#legacyTaskSection", "#legacyApprovalSection", "#legacyLogSection", "#handoffCard", "#contextAuditCard"];
          return {
            url: location.href,
            bodyClass: document.body.className,
            title: (q("#consoleWorkspaceTitle") || {}).textContent || "",
            rawTitle: (q("#consoleWorkspaceTitle") || {}).getAttribute("data-raw-title") || "",
            techText: (q("#consoleApprovalTechnicalGrid") || {}).textContent || "",
            detailsLen: (q("#consoleWorkspaceDetails") || {}).innerHTML.length,
            tabs: Boolean(q("#consoleWorkspaceTabs")),
            tabsVisible: visible(q("#consoleWorkspaceTabs")),
            activeTab: q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null,
            panelVisible: Boolean(q('[role="tabpanel"][data-tab-panel]:not([hidden])')),
            sectionsInDom: ["consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"].every((id) => Boolean(q("#" + id))),
            workbenchVisible: visible(q("#consoleWorkbenchOverview")),
            approvalsVisible: visible(q("#consoleApprovals")),
            panelsVisible: visible(q("#consoleWorkspacePanels")),
            legacyReadVisible: legacyRead.some((sel) => visible(q(sel))),
            legacyControlsVisible: visible(q("#consoleLegacyControlsLabel")) || visible(q("#consoleLegacyControls")),
            legacyControlsLabel: (q("#consoleLegacyControlsLabel") || {}).textContent || "",
            detailApprovalId: detail ? detail.getAttribute("data-approval-id") || "" : "",
            detailState: detail ? detail.getAttribute("data-state") || "" : "",
            detailExecutable: detail ? detail.getAttribute("data-executable") || "" : "",
            detailCanDecide: detail ? detail.getAttribute("data-can-decide") || "" : "",
            detailText: detail ? detail.innerText || "" : "",
            choices,
            previewState: preview ? preview.getAttribute("data-preview-state") || "" : "",
            previewText: preview ? preview.innerText || "" : "",
            overview: rect("#consoleWorkbenchOverview"),
            panels: rect("#consoleWorkspacePanels"),
            approvals: rect("#consoleApprovals"),
            approvalDetail: rect("#consoleApprovalDetail"),
            decisionStatus: (q("#consoleDecisionStatus") || {}).textContent || "",
            decisionError: (q("#consoleDecisionError") || {}).textContent || "",
            workspaceBackVisible: Boolean(q("#consoleBackButton")),
          };
        });
        const url = new URL(info.url);
        assert(url.searchParams.get("task") === target.taskId, `task query ${url.searchParams}`);
        assert(url.searchParams.get("approval") === target.approvalId, `approval query ${url.searchParams}`);
        assert(info.bodyClass.includes("console-workspace"), `body class ${info.bodyClass}`);
        // Stage 8: visible header is the human scenario name; the raw task
        // title remains in [data-raw-title] and Technical details.
        assert(info.rawTitle === "Enforce session timeout", `workspace raw title ${JSON.stringify(info.rawTitle)}`);
        assert(info.title.length > 0 && info.title !== info.rawTitle, `workspace human title ${JSON.stringify(info.title)}`);
        assert(info.detailsLen > 0, "workspace details empty (P0 regression)");
        if (info.tabs) {
          // Stage 6A: Approvals tab active; all sections remain in the DOM (hidden
          // panels) and the old overview < panels < approvals scroll order is
          // replaced by panel tabs. Verify the approval context + retained sections.
          assert(info.tabsVisible && info.activeTab === "approvals" && info.panelVisible, `stage6a tabs/approval context ${JSON.stringify({ tabs: info.tabsVisible, active: info.activeTab, panel: info.panelVisible })}`);
          assert(info.approvalsVisible && info.sectionsInDom, `stage6a approvals visible / sections retained ${JSON.stringify({ approvals: info.approvalsVisible, all: info.sectionsInDom })}`);
        } else {
          assert(info.workbenchVisible && info.approvalsVisible && info.panelsVisible, "native workbench/panels not visible");
        }
        assert(info.legacyReadVisible === false, "migrated legacy read cards must be hidden in native default workspace");
        // task-138: empty legacy-controls wrapper/label are hidden when no P3/P4/P6/steer card applies
        // (Stage 1 pending task-7); if the wrapper is shown it must carry the Stage 3B label.
        if (info.legacyControlsVisible) {
          assert(/Legacy controls/i.test(info.legacyControlsLabel) && /stage 3b/i.test(info.legacyControlsLabel), `legacy controls label: ${info.legacyControlsLabel}`);
        }
        if (!info.tabs) {
          assert(info.overview && info.panels && info.approvals && info.overview.y < info.panels.y && info.panels.y < info.approvals.y, `native section order overview < panels < approvals: ${JSON.stringify({ overview: info.overview, panels: info.panels, approvals: info.approvals })}`);
        }
        assert(info.detailApprovalId === target.approvalId, `approval detail id ${info.detailApprovalId}`);
        assert(info.detailState === "PENDING" && info.detailExecutable === "true", `approval detail state/exec: ${info.detailState}/${info.detailExecutable}`);
        assert(info.detailCanDecide === "true", `approval detail can-decide ${info.detailCanDecide}`);
        assert(info.detailText.includes(target.approvalId) || info.techText.includes(target.approvalId), "approval detail missing approval id (default or technical details)");
        assert(info.choices.length === 2, `expected server choices ACCEPT/RETURN, got ${JSON.stringify(info.choices)}`);
        assert(info.choices.some((c) => c.choice === "ACCEPT" && !c.disabled) && info.choices.some((c) => c.choice === "RETURN" && !c.disabled), `ACCEPT/RETURN not enabled: ${JSON.stringify(info.choices)}`);
        assert(info.previewState === "ok", `preview state ${info.previewState}`);
        assert(/web\/index\.html/.test(info.previewText), "E2 workspace preview (web/index.html) not shown in native approval preview");
        assert(/Diff excerpt|Updated footer copy|Old footer copy/.test(info.previewText), "preview diff excerpt not shown");
        assert(/advisory/i.test(info.previewText), "preview advisory note missing");
        // No auto-decision: no POST to /decisions and server state unchanged.
        assert(decisionPosts(diag).length === 0, `unexpected decision POST: ${JSON.stringify(decisionPosts(diag))}`);
        const approvalAfter = await approvalFromApi(page, target.approvalId);
        assert(approvalAfter.body.state === "PENDING", `after state ${approvalAfter.body.state}`);
        assert(approvalAfter.body.decisionCount === decisionsBefore, `decisionCount changed ${decisionsBefore} -> ${approvalAfter.body.decisionCount}`);
        assert(writeRequests(diag).length === 0, `unexpected write requests: ${JSON.stringify(writeRequests(diag))}`);
        // Escape returns to the list without deciding.
        await page.keyboard.press("Escape");
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 300 });
        assert(!page.url().includes("task="), `URL still has task after Escape: ${page.url()}`);
        assert((await page.locator(SELECTORS.needsRows).count()) === 3, "needs rows missing after Escape");
        const approvalFinal = await approvalFromApi(page, target.approvalId);
        assert(approvalFinal.body.state === "PENDING", `final state ${approvalFinal.body.state}`);
        assert(approvalFinal.body.decisionCount === decisionsBefore, "decisionCount changed after Escape");
        return {
          title: info.title,
          detailApprovalId: info.detailApprovalId,
          choices: info.choices.map((c) => c.choice),
          previewState: info.previewState,
          decisionsBefore,
          decisionsAfter: approvalFinal.body.decisionCount,
        };
      });
    }
  );

  await runCheck(
    "A03",
    "In-progress and Done lists: 2+2 rows, RUNNING/QUEUED/DONE phases, issue-origin title+badge, Review opens task workspace, no Goal JSON, no writes",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "progress", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "in-progress"), state);
        await settle(page, { waitMs: 500 });
        const progressRows = await page.evaluate(() =>
          Array.from(document.querySelectorAll("[data-task-row]")).map((row) => ({
            taskId: row.getAttribute("data-task-id"),
            phase: row.getAttribute("data-phase"),
            title: (row.querySelector("[data-task-title]") || {}).textContent || "",
          }))
        );
        assert(progressRows.length === 2, `progress rows ${progressRows.length}`);
        const phases = Object.fromEntries(progressRows.map((row) => [row.title, row.phase]));
        assert(phases["Refine timeline filters"] === "RUNNING", JSON.stringify(phases));
        assert(phases["Add empty-state illustration"] === "QUEUED", JSON.stringify(phases));
        const goalJson = containsGoalJson(await visibleText(page));
        assert(goalJson.length === 0, `Goal JSON in progress list: ${JSON.stringify(goalJson)}`);
        assert(writeRequests(diag).length === 0, `writes on progress view: ${JSON.stringify(writeRequests(diag))}`);
        // Open the RUNNING task via Review.
        const running = state.tasks.running;
        await page.locator(SELECTORS.reviewTask(running.taskId)).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await settle(page, { waitMs: 700 });
        const wsTitle = await page.locator(SELECTORS.workspaceTitle).textContent();
        const wsRawTitle = await page.locator(SELECTORS.workspaceTitle).getAttribute("data-raw-title");
        assert(wsRawTitle === "Refine timeline filters", `running workspace raw title ${JSON.stringify(wsRawTitle)}`);
        assert(wsTitle.length > 0 && wsTitle !== wsRawTitle, `running workspace human title ${JSON.stringify(wsTitle)}`);
        // Stage 8: raw phase/digests moved into Technical details (the default
        // Overview hero uses plain-language "in progress" copy).
        await page.locator("#consoleOverviewTechnicalDetailsSummary").click();
        await page.waitForTimeout(350);
        const wsText = await visibleText(page);
        assert(/RUNNING|Running/i.test(wsText), "RUNNING phase not shown in workspace");
        assert(decisionPosts(diag).length === 0, "unexpected decision POST opening running task");
        assert(writeRequests(diag).length === 0, `writes opening running task: ${JSON.stringify(writeRequests(diag))}`);
        await page.locator(SELECTORS.backButton).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "in-progress"), state);
        // Done list.
        await page.locator(SELECTORS.nav("done")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "done"), state);
        await settle(page, { waitMs: 500 });
        const doneRows = await page.evaluate(() =>
          Array.from(document.querySelectorAll("[data-task-row]")).map((row) => ({
            taskId: row.getAttribute("data-task-id"),
            phase: row.getAttribute("data-phase"),
            title: (row.querySelector("[data-task-title]") || {}).textContent || "",
            issue: Boolean(row.querySelector(".ac-issue-link")),
            issueLinked: (row.querySelector(".ac-issue-link") || {}).getAttribute
              ? row.querySelector(".ac-issue-link").getAttribute("data-issue-linked")
              : null,
          }))
        );
        assert(doneRows.length === 2, `done rows ${doneRows.length}`);
        const issueRow = doneRows.find((row) => row.title === "Fix the login page");
        assert(issueRow, `issue done row missing: ${JSON.stringify(doneRows)}`);
        assert(issueRow.phase === "DONE", `issue phase ${issueRow.phase}`);
        assert(issueRow.issue && issueRow.issueLinked === "true", `issue badge missing: ${JSON.stringify(issueRow)}`);
        assert(doneRows.some((row) => row.title === "Update footer copy" && row.phase === "DONE"), JSON.stringify(doneRows));
        assert(containsGoalJson(await visibleText(page)).length === 0, "Goal JSON in done list");
        assert(writeRequests(diag).length === 0, `writes on done view: ${JSON.stringify(writeRequests(diag))}`);
        // Open issue task workspace via Review.
        const issueTask = state.tasks.issueDone;
        await page.locator(SELECTORS.reviewTask(issueTask.taskId)).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await settle(page, { waitMs: 700 });
        const issueWs = await page.evaluate(() => ({
          title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
          rawTitle: (document.querySelector("#consoleWorkspaceTitle") || {}).getAttribute("data-raw-title") || "",
          issueOrigin: (document.querySelector("#consoleWorkspaceIssue") || {}).dataset?.issueOrigin,
          issueText: (document.querySelector("#consoleWorkspaceIssue") || {}).innerText || "",
          scenario: (document.querySelector("#consoleWorkspaceScenario") || {}).innerText || "",
        }));
        assert(issueWs.rawTitle === "Fix the login page", `issue workspace raw title ${JSON.stringify(issueWs.rawTitle)}`);
        assert(issueWs.title.length > 0 && issueWs.title !== issueWs.rawTitle, `issue workspace human title ${JSON.stringify(issueWs.title)}`);
        assert(issueWs.issueOrigin === "true", `issueOrigin flag ${issueWs.issueOrigin}`);
        // Stage 6A compact header shows the issue origin as "Issue: GitHub #7 · <title>"
        // (raw octo/demo#7 remains in list rows / issue data); accept either form.
        assert(/octo\/demo#7|GitHub #7/.test(issueWs.issueText), `issue origin text ${issueWs.issueText}`);
        assert(/dual[- ]approval/i.test(issueWs.scenario), `scenario text ${issueWs.scenario}`);
        assert(writeRequests(diag).length === 0, `writes opening issue workspace: ${JSON.stringify(writeRequests(diag))}`);
        await page.locator(SELECTORS.backButton).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "done"), state);
        return { progressRows, doneRows, issueWorkspace: issueWs };
      });
    }
  );

  await runCheck(
    "A04",
    "Overview is server-authoritative and read-only: task/maker-checker/issue/pending/queue/nodes/evidence metrics match API; generatedAt matches; no writes",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "overview", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "overview"), state);
        await settle(page, { waitMs: 500 });
        const api = await overviewFromApi(page, "P9");
        assert(api.status === 200, `overview api ${api.status}`);
        const metrics = await page.evaluate(() => {
          const map = {};
          for (const node of document.querySelectorAll("[data-metric]")) {
            map[node.getAttribute("data-metric")] = {
              value: (node.querySelector(".ac-metric-value") || {}).textContent?.trim() || "",
              sub: (node.querySelector(".ac-metric-sub") || {}).textContent?.trim() || "",
            };
          }
          return {
            map,
            generatedAt: (document.querySelector("#consoleOverviewGeneratedAt") || {}).dataset?.generatedAt || "",
            phaseText: Array.from(document.querySelectorAll(".ac-phase-item")).map((node) => node.textContent.trim()),
            text: (document.querySelector("#consoleOverview") || {}).innerText || "",
          };
        });
        const data = api.body;
        assert(metrics.map.tasks?.value === String(data.tasks.total), JSON.stringify(metrics.map));
        assert(metrics.map["maker-checker"]?.value === String(data.tasks.makerCheckerRequired), JSON.stringify(metrics.map));
        assert(metrics.map.issues?.value === String(data.tasks.issueLinked), JSON.stringify(metrics.map));
        assert(metrics.map["pending-approvals"]?.value === String(data.approvals.pending), JSON.stringify(metrics.map));
        assert(/Partially approved: 1/.test(metrics.map["pending-approvals"]?.sub || ""), metrics.map["pending-approvals"]?.sub);
        assert(/recorded decisions: 4/i.test(metrics.map["pending-approvals"]?.sub || ""), metrics.map["pending-approvals"]?.sub);
        assert(metrics.map.queue?.value === String(data.queue.length), JSON.stringify(metrics.map.queue));
        assert(metrics.map.nodes?.value === `${data.nodes.online} / ${data.nodes.total}`, JSON.stringify(metrics.map.nodes));
        assert(metrics.map.nodes?.value === "1 / 2", JSON.stringify(metrics.map.nodes));
        assert(metrics.map.evidence?.value === String(data.evidence.evidenceBundles), JSON.stringify(metrics.map.evidence));
        assert(metrics.generatedAt === data.generatedAt, `generatedAt ${metrics.generatedAt} vs ${data.generatedAt}`);
        for (const [phase, count] of Object.entries(data.tasks.byPhase)) {
          if (count > 0) {
            assert(
              metrics.phaseText.some((item) => item.includes(String(count))),
              `phase distribution missing ${phase} ${count}: ${JSON.stringify(metrics.phaseText)}`
            );
          }
        }
        assert(/read-only/i.test(metrics.text), "overview read-only note missing");
        assert(writeRequests(diag).length === 0, `overview writes: ${JSON.stringify(writeRequests(diag))}`);
        assert(containsGoalJson(await visibleText(page)).length === 0, "Goal JSON in overview");
        return { metrics: metrics.map, generatedAt: metrics.generatedAt, phases: metrics.phaseText };
      });
    }
  );

  await runCheck(
    "A05",
    "Nodes view is read-only and server-authoritative: N10 online, N3 offline, harness/capability shown",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "nodes", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "nodes"), state);
        await settle(page, { waitMs: 400 });
        const rows = await page.evaluate(() =>
          Array.from(document.querySelectorAll("#consoleNodes .ac-node-row[data-node-id]")).map((row) => ({
            nodeId: row.getAttribute("data-node-id"),
            online: row.getAttribute("data-online"),
            text: row.innerText,
          }))
        );
        const byId = Object.fromEntries(rows.map((row) => [row.nodeId, row]));
        assert(rows.length === 2, `node rows ${rows.length}`);
        assert(byId.N10?.online === "true", `N10: ${JSON.stringify(byId.N10)}`);
        assert(byId.N3?.online === "false", `N3: ${JSON.stringify(byId.N3)}`);
        assert(/codex/i.test(byId.N10.text), `N10 harness not shown: ${byId.N10.text}`);
        assert(writeRequests(diag).length === 0, `nodes writes: ${JSON.stringify(writeRequests(diag))}`);
        assert(containsGoalJson(await visibleText(page)).length === 0, "Goal JSON in nodes");
        return { rows };
      });
    }
  );

  await runCheck(
    "A06",
    "Settings shows identity/roles/project/language/theme/auto-refresh/approver-queue/clear-prefs and is read-only",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "settings", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "settings"), state);
        await settle(page, { waitMs: 400 });
        const settings = await page.evaluate(() => ({
          identityText: (document.querySelector('[data-settings-panel="identity"]') || {}).innerText || "",
          mode: (document.querySelector("[data-identity-mode]") || {}).getAttribute("data-identity-mode"),
          projectValue: (document.querySelector("#consoleSettingsProject") || {}).value,
          // Stage 8: language/theme choices also exist in the profile menu;
          // scope to the visible Settings panel choices.
          langChoices: Array.from(document.querySelectorAll("#consoleSettings [data-lang-choice]")).map((node) => node.getAttribute("data-lang-choice")),
          themeChoices: Array.from(document.querySelectorAll("#consoleSettings [data-theme-choice]")).map((node) => node.getAttribute("data-theme-choice")),
          autoRefresh: (document.querySelector("#consoleSettingsAutoRefresh") || {}).checked,
          approverQueue: (document.querySelector("#consoleSettingsApproverQueue") || {}).checked,
          clearButton: Boolean(document.querySelector("#consoleClearPrefs")),
          text: (document.querySelector("#consoleSettings") || {}).innerText || "",
        }));
        assert(settings.identityText.includes("carol@example.com"), settings.identityText);
        assert(settings.identityText.includes("P9:approver"), settings.identityText);
        assert(settings.mode === "trusted-header", `mode ${settings.mode}`);
        assert(settings.projectValue === "P9", `project value ${settings.projectValue}`);
        assert(JSON.stringify(settings.langChoices) === JSON.stringify(["zh", "en"]), JSON.stringify(settings.langChoices));
        assert(JSON.stringify(settings.themeChoices) === JSON.stringify(["light", "dark", "system"]), JSON.stringify(settings.themeChoices));
        assert(settings.autoRefresh === true, `autoRefresh ${settings.autoRefresh}`);
        assert(settings.approverQueue === true, `approverQueue ${settings.approverQueue}`);
        assert(settings.clearButton, "clear prefs button missing");
        assert(writeRequests(diag).length === 0, `settings writes: ${JSON.stringify(writeRequests(diag))}`);
        return settings;
      });
    }
  );

  await runCheck(
    "A07",
    "Empty project P10: empty states, zero rows, no P9 leakage; project switch via input works (P9↔P10) and overview reflects empty project",
    "P0",
    async () => {
      return withPage("operator", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "overview", project: "P9", lang: "en", theme: "light" });
        await settle(page, { waitMs: 800 });
        await switchProjectViaMenu(page, "P10");
        await page.waitForFunction(
          () =>
            new URLSearchParams(location.search).get("project") === "P10" &&
            Boolean(document.querySelector("#consoleOverview")) &&
            Boolean(
              document.querySelector('[data-empty="overview"]') ||
                (document.querySelector('[data-metric="tasks"] .ac-metric-value') || {}).textContent?.trim() === "0"
            ),
          { timeout: 15000 }
        );
        await settle(page, { waitMs: 700 });
        const emptyOverview = await page.evaluate(() => ({
          url: location.href,
          empties: Array.from(document.querySelectorAll("[data-empty]"))
            .filter((node) => {
              const style = getComputedStyle(node);
              return style.display !== "none" && style.visibility !== "hidden" && !node.closest("[hidden]") && node.getBoundingClientRect().height > 0;
            })
            .map((node) => node.getAttribute("data-empty")),
          metrics: document.querySelectorAll("[data-metric]").length,
          tasksMetric: (document.querySelector('[data-metric="tasks"] .ac-metric-value') || {}).textContent?.trim() || "",
          text: (document.querySelector("#consoleOverview") || {}).innerText || "",
          taskRows: document.querySelectorAll("[data-task-row]").length,
        }));
        assert(new URL(emptyOverview.url).searchParams.get("project") === "P10", emptyOverview.url);
        assert(emptyOverview.empties.includes("overview"), `overview empty state missing: ${JSON.stringify(emptyOverview.empties)}`);
        assert(emptyOverview.tasksMetric === "0" || emptyOverview.metrics === 0, `empty project tasks metric ${emptyOverview.tasksMetric}`);
        assert(!/Fix the login page|Update footer copy/.test(emptyOverview.text), "P9 tasks leaked into empty overview");
        // Needs view for empty project.
        await page.locator(SELECTORS.nav("needs")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "empty"), state);
        await settle(page, { waitMs: 500 });
        const emptyNeeds = await page.evaluate(() => ({
          url: location.href,
          empties: Array.from(document.querySelectorAll("[data-empty]"))
            .filter((node) => {
              const style = getComputedStyle(node);
              return style.display !== "none" && style.visibility !== "hidden" && !node.closest("[hidden]") && node.getBoundingClientRect().height > 0;
            })
            .map((node) => node.getAttribute("data-empty")),
          groupSections: document.querySelectorAll("[data-group-section]").length,
          cta: Boolean(document.querySelector('[data-section="needs-cta"]')),
          ctaAll: (document.querySelector("#consoleViewAllTasks") || {}).innerText || "",
          needsRows: document.querySelectorAll("[data-needs-row]").length,
          taskRows: document.querySelectorAll("[data-task-row]").length,
          pending: (document.querySelector("#consolePendingIndicator") || {}).textContent || "",
          text: (document.querySelector("#consoleView") || {}).innerText || "",
        }));
        assert(new URL(emptyNeeds.url).searchParams.get("project") === "P10", emptyNeeds.url);
        assert(
          JSON.stringify(emptyNeeds.empties) === JSON.stringify(["needs"]),
          `empty project must show exactly one needs empty state, got ${JSON.stringify(emptyNeeds.empties)}`
        );
        assert(emptyNeeds.groupSections === 0, `empty Needs view repeated task groups: ${emptyNeeds.groupSections}`);
        assert(emptyNeeds.cta, "empty Needs view CTA row missing");
        assert(emptyNeeds.needsRows === 0, `empty needs rows ${emptyNeeds.needsRows}`);
        assert(emptyNeeds.taskRows === 0, `empty task rows ${emptyNeeds.taskRows}`);
        assert(/No approvals are waiting|No tasks match/i.test(emptyNeeds.text), `empty copy: ${emptyNeeds.text.slice(0, 200)}`);
        assert(!/Fix the login page|Update footer copy/.test(emptyNeeds.text), "P9 tasks leaked into empty needs");
        assert(writeRequests(diag).length === 0, `project switch writes: ${JSON.stringify(writeRequests(diag))}`);
        // Switch back to P9 via the profile-menu project input.
        await switchProjectViaMenu(page, "P9");
        await page.waitForFunction(
          () =>
            new URLSearchParams(location.search).get("project") === "P9",
          { timeout: 15000 }
        );
        await page.locator(SELECTORS.nav("overview")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "overview"), state);
        const backToP9 = await page.evaluate(() => ({
          url: location.href,
          tasks: (document.querySelector('[data-metric="tasks"] .ac-metric-value') || {}).textContent?.trim(),
        }));
        assert(new URL(backToP9.url).searchParams.get("project") === "P9", backToP9.url);
        assert(backToP9.tasks === "7", `after switching back to P9 tasks metric=${backToP9.tasks}`);
        return { emptyOverview, emptyNeeds };
      });
    }
  );

  await runCheck(
    "A08",
    "Theme + language persist via prefs (scoped localStorage ac.ui.v1.*), query overrides don't corrupt stored prefs, toggles work, no forbidden storage",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "settings", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "settings"), state);
        await settle(page, { waitMs: 400 });
        // Stage 8: language/theme choices live in Settings + the profile menu.
        await chooseLanguage(page, "zh");
        await page.waitForFunction(() => document.documentElement.lang === "zh", { timeout: 10000 });
        await chooseTheme(page, "dark");
        await page.waitForFunction(() => document.documentElement.dataset.theme === "dark", { timeout: 10000 });
        await settle(page, { waitMs: 400 });
        const zhText = await visibleText(page);
        assert(/设置/.test(zhText), `Chinese settings text missing: ${zhText.slice(0, 120)}`);
        const stored = await storageAudit(page);
        const findings = storageFindings(stored);
        assert(findings.length === 0, `storage findings: ${JSON.stringify(findings)}`);
        const localKeys = Object.keys(stored.localStorage);
        assert(localKeys.length >= 2, `expected persisted lang+theme keys, got ${JSON.stringify(localKeys)}`);
        assert(localKeys.every((key) => key.startsWith("ac.ui.v1")), `unexpected storage keys ${JSON.stringify(localKeys)}`);
        // Reload without query: stored zh/dark must persist.
        await page.goto(`${state.webUrl}/?view=settings&project=P9`, { waitUntil: "domcontentloaded" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "settings"), state);
        await settle(page, { waitMs: 500 });
        const afterReload = await page.evaluate(() => ({
          lang: document.documentElement.lang,
          theme: document.documentElement.dataset.theme,
          title: document.title,
          text: (document.querySelector("#consoleView") || {}).innerText || "",
        }));
        assert(afterReload.lang === "zh", `persisted lang ${afterReload.lang}`);
        assert(afterReload.theme === "dark", `persisted theme ${afterReload.theme}`);
        assert(/中文/.test(afterReload.title) || /控制台/.test(afterReload.title), `zh title ${afterReload.title}`);
        const storedAfterReload = await storageAudit(page);
        assert(storageFindings(storedAfterReload).length === 0, "storage findings after reload");
        // Query override: en/light without destroying stored zh/dark.
        await page.goto(`${state.webUrl}/?lang=en&theme=light&view=settings&project=P9`, {
          waitUntil: "domcontentloaded",
        });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "settings"), state);
        await settle(page, { waitMs: 500 });
        const override = await page.evaluate(() => ({
          lang: document.documentElement.lang,
          theme: document.documentElement.dataset.theme,
          htmlText: (document.querySelector("#consoleView") || {}).innerText || "",
        }));
        assert(override.lang === "en", `query override lang ${override.lang}`);
        assert(override.theme === "light", `query override theme ${override.theme}`);
        const overrideTitle = await page.locator(SELECTORS.viewTitle).textContent();
        assert(
          /Settings/.test(overrideTitle || "") || /Identity|Trusted proxy/.test(override.htmlText),
          `query override en text missing (title=${overrideTitle})`
        );
        const storedAfterOverride = await storageAudit(page);
        const storedValues = JSON.stringify(storedAfterOverride.localStorage);
        assert(/zh/.test(storedValues) && /dark/.test(storedValues), `stored prefs were overwritten by query override: ${storedValues}`);
        // Stage 8: language/theme toggles are the profile-menu choices.
        await chooseLanguage(page, "zh");
        await page.waitForFunction(() => document.documentElement.lang === "zh", { timeout: 10000 });
        const afterToggleLang = await page.evaluate(() => document.documentElement.lang);
        assert(afterToggleLang === "zh", `topbar lang toggle -> ${afterToggleLang}`);
        await chooseTheme(page, "dark");
        await page.waitForFunction(() => document.documentElement.dataset.theme !== "light", { timeout: 10000 });
        const afterToggleTheme = await page.evaluate(() => document.documentElement.dataset.theme);
        assert(["dark", "light"].includes(afterToggleTheme), `topbar theme toggle -> ${afterToggleTheme}`);
        assert(writeRequests(diag).length === 0, `theme/lang writes: ${JSON.stringify(writeRequests(diag))}`);
        return {
          storedKeys: localKeys,
          afterReload: { lang: afterReload.lang, theme: afterReload.theme, title: afterReload.title },
          override: { lang: override.lang, theme: override.theme },
          toggles: { lang: afterToggleLang, theme: afterToggleTheme },
        };
      });
    }
  );

  await runCheck(
    "A09",
    "Legacy fallback ?legacy=1 shows the full legacy console (no console shell), identity/tasks/create/overview present, banner links back to console",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(urlFor(state, { legacy: true, project: "P9" }), { waitUntil: "domcontentloaded" });
        await waitForLegacy(page);
        await settle(page, { waitMs: 900 });
        const legacy = await page.evaluate(() => ({
          bodyClass: document.body.className,
          consoleVisible: (() => {
            const el = document.querySelector("#consoleRoot");
            return Boolean(el && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          })(),
          legacyVisible: (() => {
            const el = document.querySelector("#legacyShell");
            return Boolean(el && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          })(),
          bannerVisible: (() => {
            const el = document.querySelector("#consoleLegacyBanner");
            return Boolean(el && !el.hidden && el.getBoundingClientRect().height > 0);
          })(),
          bannerText: (document.querySelector("#consoleLegacyBanner") || {}).innerText || "",
          bannerHref: (document.querySelector("#consoleLegacyBanner a") || {}).getAttribute?.("href") || "",
          identity: (document.querySelector("#identityDisplay") || {}).textContent || "",
          tasksSection: Boolean(document.querySelector("#legacyTasksSection")),
          createSection: Boolean(document.querySelector("#legacyCreateSection")),
          overviewCard: Boolean(document.querySelector("#overviewCard")),
          taskSectionVisible: (() => {
            const el = document.querySelector("#legacyTaskSection");
            return Boolean(el && getComputedStyle(el).display !== "none");
          })(),
          legacyText: (document.querySelector("#legacyShell") || {}).innerText || "",
        }));
        assert(legacy.bodyClass.includes("legacy-mode"), `body class ${legacy.bodyClass}`);
        assert(legacy.consoleVisible === false, "console root must be hidden in legacy mode");
        assert(legacy.legacyVisible === true, "legacy shell must be visible");
        assert(legacy.bannerVisible === true, "legacy banner missing");
        assert(/Legacy console/i.test(legacy.bannerText), legacy.bannerText.slice(0, 120));
        assert(legacy.bannerHref && !legacy.bannerHref.includes("legacy=1"), `banner back href ${legacy.bannerHref}`);
        assert(legacy.identity.includes("carol@example.com"), legacy.identity);
        assert(legacy.tasksSection && legacy.createSection && legacy.overviewCard, "legacy sections missing");
        assert(/Load tasks/.test(legacy.legacyText), "legacy load-tasks control missing");
        assert(/Create task/.test(legacy.legacyText), "legacy create control missing");
        const errors = pageDiagErrors(diag);
        assert(errors.pageErrors.length === 0, `legacy pageErrors: ${JSON.stringify(errors.pageErrors)}`);
        assert(writeRequests(diag).length === 0, `legacy fallback writes: ${JSON.stringify(writeRequests(diag))}`);
        // Legacy workspace deep link under ?legacy=1: the full legacy approval
        // card (preview + server choices) remains the legacy contract and must
        // still work; no native workbench, no auto-decision.
        const target = state.tasks.pendingQuorumPartial;
        await page.goto(
          urlFor(state, {
            legacy: true,
            project: "P9",
            task: target.taskId,
            approval: target.approvalId,
          }),
          { waitUntil: "domcontentloaded" }
        );
        await waitForLegacy(page);
        await page.waitForFunction(
          (approvalId) => {
            const card = document.querySelector("#legacyApprovalSection");
            const visible = Boolean(card && getComputedStyle(card).display !== "none" && card.getBoundingClientRect().height > 0);
            return Boolean(
              visible &&
                (card.innerText || "").includes(approvalId) &&
                document.querySelectorAll("#legacyApprovalSection button").length >= 1
            );
          },
          target.approvalId,
          { timeout: 20000 }
        );
        await settle(page, { waitMs: 800 });
        const legacyWorkspace = await page.evaluate(() => {
          const approvalCard = document.querySelector("#legacyApprovalSection");
          const taskCard = document.querySelector("#legacyTaskSection");
          const visible = (el) =>
            Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          return {
            url: location.href,
            title: (document.querySelector("#legacyTaskTitle, #consoleWorkspaceTitle") || {}).textContent || "",
            taskVisible: visible(taskCard),
            approvalVisible: visible(approvalCard),
            approvalText: (approvalCard || {}).innerText || "",
            buttons: Array.from(document.querySelectorAll("#legacyApprovalSection button")).map((b) => (b.innerText || "").trim()),
            nativeVisible: visible(document.querySelector("#consoleWorkbenchOverview")),
            handoffCard: Boolean(document.querySelector("#handoffCard")),
            contextAuditCard: Boolean(document.querySelector("#contextAuditCard")),
            goalRevisionCard: Boolean(document.querySelector("#goalRevisionCard")),
            legacyLogSection: Boolean(document.querySelector("#legacyLogSection")),
          };
        });
        assert(legacyWorkspace.taskVisible && legacyWorkspace.approvalVisible, "legacy deep link did not show legacy task/approval cards");
        assert(!legacyWorkspace.nativeVisible, "native workbench rendered in ?legacy=1 fallback");
        assert(legacyWorkspace.approvalText.includes("web/index.html"), "legacy approval preview missing web/index.html");
        assert(/Diff excerpt|Updated footer copy|Old footer copy/.test(legacyWorkspace.approvalText), "legacy approval preview diff missing");
        assert(
          legacyWorkspace.buttons.some((text) => /accept/i.test(text)) &&
            legacyWorkspace.buttons.some((text) => /return/i.test(text)),
          `legacy approval choices missing: ${JSON.stringify(legacyWorkspace.buttons)}`
        );
        const legacyApprovalAfter = await approvalFromApi(page, target.approvalId);
        assert(legacyApprovalAfter.body.state === "PENDING", `legacy deep link changed approval state: ${legacyApprovalAfter.body.state}`);
        assert(decisionPosts(diag).length === 0, `legacy deep link auto-decided: ${JSON.stringify(decisionPosts(diag))}`);
        assert(writeRequests(diag).length === 0, `legacy deep link wrote request: ${JSON.stringify(writeRequests(diag))}`);
        // Click the banner back link and confirm the console returns (for the
        // deep-linked task this is the native workspace, whose legacy controls
        // area legitimately keeps #legacyShell visible; legacy-mode class and
        // empty console root are the legacy-specific signals).
        await page.locator("#consoleLegacyBanner a").click();
        await page.waitForLoadState("domcontentloaded");
        await settle(page, { waitMs: 900 });
        const back = await page.evaluate(() => {
          const q = (sel) => document.querySelector(sel);
          const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          return {
            url: location.href,
            bodyClass: document.body.className,
            consoleVisible: Boolean(q("#consoleRoot")?.children.length),
            legacyVisible: vis(q("#legacyShell")),
            nativeVisible: vis(q("#consoleWorkbenchOverview")),
            needsRows: document.querySelectorAll("[data-needs-row]").length,
            title: (q("#consoleWorkspaceTitle")?.textContent || "").trim(),
            legacyMode: document.body.classList.contains("legacy-mode"),
          };
        });
        assert(!back.url.includes("legacy=1"), `banner back URL ${back.url}`);
        assert(back.consoleVisible === true && back.legacyMode === false, JSON.stringify(back));
        assert(back.nativeVisible || back.needsRows > 0 || back.title.length > 0, `banner back did not restore console content: ${JSON.stringify(back)}`);
        return {
          bannerHref: legacy.bannerHref,
          identity: legacy.identity,
          backUrl: back.url,
          legacyWorkspace: {
            title: legacyWorkspace.title,
            buttons: legacyWorkspace.buttons,
            approvalState: legacyApprovalAfter.body.state,
          },
        };
      });
    }
  );

  await runCheck(
    "A10",
    "Deep link + reload: ?task=&approval= opens the native workbench approval detail and survives reload without auto-decision; approval remains PENDING 1/2 and no decisions wrote",
    "P0",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        const target = state.tasks.pendingQuorumPartial;
        const waitDetail = () =>
          page.waitForFunction(
            (approvalId) => {
              const detail = document.querySelector("#consoleApprovalDetail");
              return Boolean(
                detail &&
                  detail.getAttribute("data-approval-id") === approvalId &&
                  detail.getAttribute("data-state") === "PENDING"
              );
            },
            target.approvalId,
            { timeout: 25000 }
          );
        await goto(page, { task: target.taskId, approval: target.approvalId, project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await waitDetail();
        await settle(page, { waitMs: 600 });
        const first = await page.evaluate(() => ({
          url: location.href,
          title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
          rawTitle: (document.querySelector("#consoleWorkspaceTitle") || {}).getAttribute("data-raw-title") || "",
          details: (document.querySelector("#consoleWorkspaceDetails") || {}).innerHTML.length,
          // Stage 6A: ?approval= opens the Approvals tab (overview is in a hidden
          // panel); the workspace is present when tabs + an active panel are shown.
          workbenchVisible: (() => {
            const tabs = document.querySelector("#consoleWorkspaceTabs");
            const el = document.querySelector("#consoleWorkbenchOverview");
            if (tabs) return Boolean(tabs.getClientRects().length > 0 && document.querySelector('[role="tabpanel"][data-tab-panel]:not([hidden])'));
            return Boolean(el && el.getBoundingClientRect().height > 0);
          })(),
          legacyReadVisible: ["#legacyTaskSection", "#legacyApprovalSection"].some((sel) => {
            const el = document.querySelector(sel);
            return Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          }),
        }));
        assert(first.url.includes(`task=${target.taskId}`), first.url);
        assert(first.url.includes(`approval=${target.approvalId}`), first.url);
        assert(first.rawTitle === "Enforce session timeout", `deep link raw title ${JSON.stringify(first.rawTitle)}`);
        assert(first.title.length > 0 && first.title !== first.rawTitle, `deep link human title ${JSON.stringify(first.title)}`);
        assert(first.details > 0, "workspace details empty");
        assert(first.workbenchVisible && first.legacyReadVisible === false, `native deep link surface ${JSON.stringify(first)}`);
        // Reload the exact deep link.
        await page.reload({ waitUntil: "domcontentloaded" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await waitDetail();
        await settle(page, { waitMs: 600 });
        const second = await page.evaluate(() => {
          const detail = document.querySelector("#consoleApprovalDetail");
          return {
            url: location.href,
            title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
            rawTitle: (document.querySelector("#consoleWorkspaceTitle") || {}).getAttribute("data-raw-title") || "",
            deepLink: (document.querySelector("#consoleWorkspaceNote") || {}).dataset?.deepLink,
            deepLinkNotice: Boolean(document.querySelector("#consoleDeepLinkNotice") && document.querySelector("#consoleDeepLinkNotice").getBoundingClientRect().height > 0),
            detailId: detail?.getAttribute("data-approval-id") || "",
            detailState: detail?.getAttribute("data-state") || "",
            legacyReadVisible: ["#legacyTaskSection", "#legacyApprovalSection"].some((sel) => {
              const el = document.querySelector(sel);
              return Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
            }),
          };
        });
        assert(second.rawTitle === "Enforce session timeout", second.rawTitle);
        assert(second.title.length > 0 && second.title !== second.rawTitle, `deep link human title after reload ${JSON.stringify(second.title)}`);
        // Stage 8: deep-link recognition is shown by the one-time toast after a
        // reload (dismissal is in-memory), not the legacy note data attribute.
        assert(second.deepLinkNotice === true, `deep link notice after reload ${second.deepLinkNotice}`);
        assert(second.detailId === target.approvalId && second.detailState === "PENDING", `native detail after reload ${JSON.stringify(second)}`);
        assert(second.legacyReadVisible === false, "legacy read cards visible after reload in native default");
        assert(decisionPosts(diag).length === 0, `reload decision posts: ${JSON.stringify(decisionPosts(diag))}`);
        const approval = await approvalFromApi(page, target.approvalId);
        assert(approval.body.state === "PENDING", `state after reload ${approval.body.state}`);
        assert(approval.body.decisionCount === 1, `decisionCount after reload ${approval.body.decisionCount}`);
        assert(approval.body.approvalsRemaining === 1, `remaining ${approval.body.approvalsRemaining}`);
        return { first, second, decisions: approval.body.decisionCount };
      });
    }
  );

  await runCheck(
    "A11",
    "Needs CTA -> all-tasks view (?view=tasks): 3 groups / 7 rows, enriched titles, no writes; Needs-you stays approval-only",
    "P1",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await page.locator("#consoleViewAllTasks").click();
        await page.waitForFunction(
          () => {
            const rows = document.querySelectorAll("[data-task-row]").length;
            const groups = document.querySelectorAll("[data-group-section]").length;
            const titles = Array.from(document.querySelectorAll("[data-task-row] [data-task-title]")).map(
              (node) => node.textContent
            );
            return (
              rows === 7 &&
              groups === 3 &&
              ["Update footer copy", "Fix the login page", "Harden the login page"].every((title) =>
                titles.includes(title)
              )
            );
          },
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 500 });
        const all = await page.evaluate(() => ({
          url: location.href,
          view: document.querySelector("#consoleView")?.getAttribute("data-view"),
          groups: Array.from(document.querySelectorAll("[data-group-section]")).map((node) => node.getAttribute("data-group-section")),
          rows: Array.from(document.querySelectorAll("[data-task-row]")).map((row) => ({
            taskId: row.getAttribute("data-task-id"),
            group: row.getAttribute("data-group"),
            phase: row.getAttribute("data-phase"),
            title: (row.querySelector("[data-task-title]") || {}).textContent || "",
          })),
        }));
        assert(all.view === "tasks", `all-tasks view data-view=${all.view}`);
        assert(
          JSON.stringify(all.groups) === JSON.stringify(["needs", "progress", "done"]),
          `all-tasks groups ${JSON.stringify(all.groups)}`
        );
        assert(all.rows.length === 7, `all-tasks rows ${all.rows.length}`);
        const byGroup = Object.fromEntries(all.groups.map((g) => [g, all.rows.filter((r) => r.group === g).length]));
        assert(byGroup.needs === 3 && byGroup.progress === 2 && byGroup.done === 2, JSON.stringify(byGroup));
        assert(containsGoalJson(await visibleText(page)).length === 0, "Goal JSON in all-tasks view");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "writes in all-tasks view");
        return { view: all.view, groups: all.groups, byGroup, rows: all.rows.length };
      });
    }
  );

  await runCheck(
    "A12",
    "Stale approval/task navigation (native): Review pending approval → Back → Done → Review DONE task carries no stale approval-5 context or enabled decide buttons; New task clears old context",
    "P1",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        const approval = state.tasks.pendingQuorumPartial;
        const doneTask = state.tasks.issueDone;
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 500 });
        const approvalBefore = await approvalFromApi(page, approval.approvalId);
        await page.locator(SELECTORS.reviewNeeds(approval.approvalId)).click();
        await page.waitForFunction(
          (ids) =>
            new URLSearchParams(location.search).get("task") === ids.task &&
            new URLSearchParams(location.search).get("approval") === ids.approval,
          { task: approval.taskId, approval: approval.approvalId },
          { timeout: 15000 }
        );
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await page.waitForFunction(
          (approvalId) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === approvalId,
          approval.approvalId,
          { timeout: 25000 }
        );
        await settle(page, { waitMs: 600 });
        const first = await page.evaluate(() => {
          const detail = document.querySelector("#consoleApprovalDetail");
          return {
            url: location.href,
            title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
            rawTitle: (document.querySelector("#consoleWorkspaceTitle") || {}).getAttribute("data-raw-title") || "",
            detailId: detail?.getAttribute("data-approval-id") || "",
            detailState: detail?.getAttribute("data-state") || "",
            choices: Array.from(document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]')).map((b) => ({
              choice: b.getAttribute("data-choice") || "",
              disabled: b.disabled === true || b.getAttribute("aria-disabled") === "true",
            })),
          };
        });
        assert(first.rawTitle === "Enforce session timeout", `first workspace raw title ${first.rawTitle}`);
        assert(first.title.length > 0 && first.title !== first.rawTitle, `first workspace human title ${first.title}`);
        assert(first.detailId === approval.approvalId && first.detailState === "PENDING", `first native detail ${JSON.stringify(first)}`);
        assert(first.choices.some((c) => c.choice === "ACCEPT" && !c.disabled), `first ACCEPT not enabled: ${JSON.stringify(first.choices)}`);
        // Back -> Done -> Review task-4 (a DONE task with a DECIDED approval, no pending approval).
        await page.locator(SELECTORS.backButton).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        assert(!page.url().includes("task=") && !page.url().includes("approval="), `stale task/approval in URL after Back: ${page.url()}`);
        await page.locator(SELECTORS.nav("done")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "done"), state);
        await settle(page, { waitMs: 450 });
        await page.locator(SELECTORS.reviewTask(doneTask.taskId)).click();
        await page.waitForFunction(
          (id) => new URLSearchParams(location.search).get("task") === id,
          doneTask.taskId,
          { timeout: 15000 }
        );
        await waitForScreen(page, { wait: "workspace-task" }, state);
        await settle(page, { waitMs: 1200 });
        const task4 = await page.evaluate(() => {
          const q = (sel) => document.querySelector(sel);
          const viewText = (q("#consoleView") || {}).innerText || "";
          const detail = q("#consoleApprovalDetail");
          const approvalText = detail ? detail.innerText || "" : "";
          const wrapText = (q("#consoleWorkspaceApproval") || {}).innerText || "";
          let currentApproval = null;
          try {
            currentApproval = window.ACBridge?.getCurrentApproval?.() || null;
          } catch {
            currentApproval = "error";
          }
          const visible = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          return {
            url: location.href,
            title: (q("#consoleWorkspaceTitle") || {}).textContent || "",
            rawTitle: (q("#consoleWorkspaceTitle") || {}).getAttribute("data-raw-title") || "",
            viewText,
            approvalText,
            wrapText,
            detailId: detail?.getAttribute("data-approval-id") || "",
            detailState: detail?.getAttribute("data-state") || "",
            choices: Array.from(document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]')).map((b) => ({
              choice: b.getAttribute("data-choice") || "",
              disabled: b.disabled === true || b.getAttribute("aria-disabled") === "true",
            })),
            legacyButtons: Array.from(document.querySelectorAll("#legacyApprovalSection button")).map((b) => (b.innerText || "").trim()),
            hasApproval5: viewText.includes("approval-5") || approvalText.includes("approval-5") || wrapText.includes("approval-5"),
            currentApproval,
            nativeVisible: visible(q("#consoleWorkbenchOverview")),
            legacyReadVisible: visible(q("#legacyApprovalSection")),
          };
        });
        assert(new URL(task4.url).searchParams.get("task") === doneTask.taskId, `task-4 URL ${task4.url}`);
        assert(!new URL(task4.url).searchParams.get("approval"), `task-4 URL kept stale approval param: ${task4.url}`);
        assert(task4.rawTitle === "Fix the login page", `task-4 raw title ${task4.rawTitle}`);
        assert(task4.title.length > 0 && task4.title !== task4.rawTitle, `task-4 human title ${task4.title}`);
        assert(task4.nativeVisible && task4.legacyReadVisible === false, "task-4 native workbench missing or legacy read cards visible");
        assert(!task4.hasApproval5, "approval-5 context leaked into task-4 workspace");
        assert(task4.detailId !== approval.approvalId, "stale approval-5 selected in task-4 native detail");
        assert(!task4.choices.some((c) => !c.disabled), `stale enabled decide buttons on task-4: ${JSON.stringify(task4.choices)}`);
        assert(task4.currentApproval === null, `stale bridge currentApproval: ${JSON.stringify(task4.currentApproval)}`);
        assert(!task4.legacyButtons.some((text) => /accept|return/i.test(text)), `stale legacy Accept/Return buttons on task-4: ${JSON.stringify(task4.legacyButtons)}`);
        // New task from the task-4 workspace must start clean and carry no approval-5.
        // Stage 8: New task is list-only (hidden in workspace), so return to the
        // Done list first — the clean-context assertions below are unchanged.
        await page.locator(SELECTORS.backButton).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "done"), state);
        await settle(page, { waitMs: 400 });
        await page.locator(SELECTORS.newTask).click();
        await page.waitForFunction(
          () =>
            new URLSearchParams(location.search).get("view") === "create" &&
            Boolean(document.querySelector("#consoleWizard")),
          { timeout: 15000 }
        );
        await settle(page, { waitMs: 900 });
        await showAdvancedWizard(page);
        const create = await page.evaluate(() => {
          let currentApproval = null;
          try {
            currentApproval = window.ACBridge?.getCurrentApproval?.() || null;
          } catch {
            currentApproval = "error";
          }
          const visible = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
          return {
            url: location.href,
            view: document.querySelector("#consoleView")?.getAttribute("data-view"),
            requirement: document.querySelector("#wizardRequirement")?.value || "",
            step: document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]')?.getAttribute("data-wizard-step"),
            workbenchVisible: visible(document.querySelector("#consoleWorkbenchOverview")) || visible(document.querySelector("#consoleApprovals")),
            legacyApprovalVisible: visible(document.querySelector("#legacyApprovalSection")),
            bodyHasApproval5: ((document.querySelector("#consoleView") || {}).innerText || "").includes("approval-5"),
            currentApproval,
          };
        });
        const createUrl = new URL(create.url);
        assert(createUrl.searchParams.get("view") === "create", `New task URL ${create.url}`);
        for (const forbidden of ["task", "approval", "scenario", "step"]) {
          assert(!createUrl.searchParams.get(forbidden), `New task URL kept ${forbidden}: ${create.url}`);
        }
        assert(create.view === "create" && create.step === "1", `create state ${JSON.stringify(create)}`);
        assert(create.requirement === "", `New task requirement not empty: ${create.requirement}`);
        assert(create.legacyApprovalVisible === false && create.bodyHasApproval5 === false, "old approval surface leaked into create");
        assert(create.workbenchVisible === false, "native workbench leaked into create mode");
        assert(create.currentApproval === null, `stale bridge currentApproval in create: ${JSON.stringify(create.currentApproval)}`);
        assert(decisionPosts(diag).length === 0, "unexpected decision POST in stale navigation flow");
        assert(taskPosts(diag).length === 0, "unexpected task POST in stale navigation flow");
        assert(writeRequests(diag).length === 0, `writes in stale navigation flow: ${JSON.stringify(writeRequests(diag))}`);
        const approvalAfter = await approvalFromApi(page, approval.approvalId);
        assert(approvalAfter.body.state === "PENDING", `approval-5 state changed: ${approvalAfter.body.state}`);
        assert(approvalAfter.body.decisionCount === approvalBefore.body.decisionCount, "approval-5 decisions changed");
        return {
          firstTitle: first.title,
          firstDetail: first.detailId,
          task4Title: task4.title,
          task4Detail: task4.detailId,
          task4Url: task4.url,
          createUrl: create.url,
          currentApprovalAfterSwitch: task4.currentApproval,
          approval5StillPending: approvalAfter.body.state,
        };
      });
    }
  );

  await runCheck(
    "A13",
    "Invalid/mismatched deep links: malformed id, missing task/approval and task/approval mismatch render actionable workspace error + retry/back, never fabricate a workspace/approval or decide",
    "P1",
    async () => {
      async function openDeepLink(page, query, expectedAttr) {
        await page.goto(urlFor(state, { project: "P9", lang: "en", theme: "light", ...query }), {
          waitUntil: "domcontentloaded",
        });
        await page.waitForFunction(
          (expected) => {
            const box = document.querySelector("#consoleWorkspaceError");
            return Boolean(
              box &&
                box.getBoundingClientRect().height > 0 &&
                box.getAttribute("data-workspace-error") === expected
            );
          },
          expectedAttr,
          { timeout: 20000 }
        );
        await settle(page, { waitMs: 600 });
        return page.evaluate(() => {
          const box = document.querySelector("#consoleWorkspaceError");
          return {
            url: location.href,
            attr: box?.getAttribute("data-workspace-error") || "",
            text: box?.innerText || "",
            role: box?.getAttribute("role") || "",
            focused: document.activeElement?.id || "",
            retry: Boolean(document.querySelector("#consoleWorkspaceRetry")),
            back: Boolean(document.querySelector('#consoleWorkspaceError [data-action="back"]')),
            title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
            hasAccept: Array.from(document.querySelectorAll("#legacyApprovalSection button, #consoleView button"))
              .filter((button) => {
                const rect = button.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0 && !button.closest("[hidden]");
              })
              .some((button) => /^(accept|return|approve|reject)/i.test((button.innerText || "").trim())),
            hasApproval4: ((document.querySelector("#consoleView") || {}).innerText || "").includes("approval-4"),
          };
        });
      }
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        // 1) Malformed id: rejected before any API load; URL drops unsafe task/approval.
        const malformed = await openDeepLink(page, { task: "../bad id" }, "INVALID_DEEP_LINK");
        assert(malformed.role === "alert", `malformed role ${malformed.role}`);
        assert(/invalid|safe identifiers|Nothing was loaded/i.test(malformed.text), `malformed error text: ${malformed.text.slice(0, 220)}`);
        assert(malformed.focused === "consoleWorkspaceError", `malformed error not focused: ${malformed.focused}`);
        assert(!malformed.retry && malformed.back, `malformed controls retry=${malformed.retry} back=${malformed.back}`);
        const malformedUrl = new URL(malformed.url);
        assert(!malformedUrl.searchParams.get("task") && !malformedUrl.searchParams.get("approval"), `unsafe id kept in URL: ${malformed.url}`);
        assert(malformed.title === "Could not open workspace", `malformed fake title: ${malformed.title}`);
        assert(!malformed.hasAccept, "Accept/Return rendered for malformed deep link");
        assert(diag.httpErrors.length === 0, `malformed deep link made failing API calls: ${JSON.stringify(diag.httpErrors)}`);
        await page.locator('#consoleWorkspaceError [data-action="back"]').click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        assert(!page.url().includes("task="), `back after malformed kept task: ${page.url()}`);
        assert((await page.locator(SELECTORS.needsRows).count()) === 3, "malformed back did not return to Needs");
        // 2) Missing task: real 404 -> LOAD_FAILED error with retry + back (no fabricated workspace).
        const beforeMissing = diag.httpErrors.length;
        const missingTask = await openDeepLink(page, { task: "task-does-not-exist" }, "LOAD_FAILED");
        assert(/404|NOT_FOUND|task not found/i.test(missingTask.text), `missing task error text: ${missingTask.text.slice(0, 240)}`);
        assert(missingTask.role === "alert" && missingTask.focused === "consoleWorkspaceError", "missing task error not alert/focused");
        assert(missingTask.retry && missingTask.back, "missing task retry/back missing");
        assert(missingTask.title === "Could not open workspace", `missing task fake title: ${missingTask.title}`);
        assert(!missingTask.hasAccept, "Accept/Return rendered for missing task");
        assert(
          diag.httpErrors.slice(beforeMissing).some((entry) => entry.status === 404 && /\/api\/v1\/tasks\/task-does-not-exist/.test(entry.url)),
          "missing task did not hit the real 404 API"
        );
        await page.locator("#consoleWorkspaceRetry").click();
        await page.waitForFunction(
          () => document.querySelector("#consoleWorkspaceError")?.getAttribute("data-workspace-error") === "LOAD_FAILED",
          { timeout: 12000 }
        );
        await settle(page, { waitMs: 500 });
        await page.locator('#consoleWorkspaceError [data-action="back"]').click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        assert((await page.locator(SELECTORS.needsRows).count()) === 3, "missing task back did not return to Needs");
        // 3) Missing approval: LOAD_FAILED with retry/back; never fabricates approval.
        const missingApproval = await openDeepLink(page, { approval: "approval-does-not-exist" }, "LOAD_FAILED");
        assert(/404|NOT_FOUND|approval not found/i.test(missingApproval.text), `missing approval error text: ${missingApproval.text.slice(0, 240)}`);
        assert(missingApproval.retry && missingApproval.back && !missingApproval.hasAccept, "missing approval controls wrong");
        await page.locator('#consoleWorkspaceError [data-action="back"]').click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        // 4) Task/approval mismatch: real task+approval both exist but belong to different tasks.
        const mismatch = await openDeepLink(page, { task: "task-7", approval: "approval-4" }, "APPROVAL_TASK_MISMATCH");
        assert(/does not belong|mismatch|Nothing was loaded/i.test(mismatch.text), `mismatch error text: ${mismatch.text.slice(0, 240)}`);
        assert(mismatch.focused === "consoleWorkspaceError" && mismatch.retry && mismatch.back, "mismatch error controls wrong");
        assert(!mismatch.hasAccept, "mismatch rendered Accept/Return");
        assert(!mismatch.hasApproval4, "approval-4 content leaked into mismatched workspace");
        const approval4 = await approvalFromApi(page, "approval-4");
        assert(approval4.body.state === "PENDING", `approval-4 state changed: ${approval4.body.state}`);
        await page.locator('#consoleWorkspaceError [data-action="back"]').click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        assert(decisionPosts(diag).length === 0, "invalid/mismatched deep links submitted a decision");
        assert(writeRequests(diag).length === 0, "invalid/mismatched deep links wrote API");
        assert(taskPosts(diag).length === 0, "invalid/mismatched deep links created a task");
        assert(diag.pageErrors.length === 0, `pageErrors in deep-link checks: ${JSON.stringify(diag.pageErrors)}`);
        return {
          malformed: { attr: malformed.attr, url: malformed.url, focused: malformed.focused },
          missingTask: { attr: missingTask.attr, retry: missingTask.retry },
          missingApproval: { attr: missingApproval.attr, retry: missingApproval.retry },
          mismatch: { attr: mismatch.attr, title: mismatch.title, focused: mismatch.focused },
          expectedHttp404s: diag.httpErrors.filter((entry) => entry.status === 404).length,
        };
      });
    }
  );

  await runCheck(
    "A14",
    "Auto-refresh across >5s preserves keyboard focus, input value and scroll on Needs, workspace approval and create requirement; no auto-decide/no auto-create",
    "P1",
    async () => {
      const needs = await withPage(
        "carol",
        { viewport: viewportFor("390x844"), lang: "en", theme: "light" },
        async (page, diag) => {
          const approvalId = state.tasks.pendingQuorumPartial.approvalId;
          await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
          await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
          await settle(page, { waitMs: 800 });
          await page.evaluate(() => window.scrollTo(0, 180));
          await page.waitForTimeout(200);
          const target = page.locator(SELECTORS.reviewNeeds(approvalId)).first();
          await target.focus();
          const before = await page.evaluate((id) => ({
            approvalId: document.activeElement?.getAttribute("data-approval-id"),
            tag: document.activeElement?.tagName,
            text: (document.activeElement || {}).innerText || "",
            scrollY: Math.round(window.scrollY),
            rows: document.querySelectorAll("[data-needs-row]").length,
          }), approvalId);
          assert(before.approvalId === approvalId, `Review did not take focus: ${JSON.stringify(before)}`);
          await page.waitForTimeout(6300);
          const after = await page.evaluate((id) => ({
            approvalId: document.activeElement?.getAttribute("data-approval-id"),
            tag: document.activeElement?.tagName,
            text: (document.activeElement || {}).innerText || "",
            scrollY: Math.round(window.scrollY),
            rows: document.querySelectorAll("[data-needs-row]").length,
          }), approvalId);
          assert(after.approvalId === approvalId, `focus lost from Review after auto-refresh: ${JSON.stringify({ before, after })}`);
          assert(Math.abs(after.scrollY - before.scrollY) <= 2, `scroll changed across auto-refresh: ${before.scrollY} -> ${after.scrollY}`);
          assert(after.rows === 3, `needs rows after refresh ${after.rows}`);
          assert(decisionPosts(diag).length === 0, "auto-refresh submitted a decision");
          const approval = await approvalFromApi(page, approvalId);
          assert(approval.body.state === "PENDING", `approval state after refresh ${approval.body.state}`);
          return { focusedApproval: after.approvalId, scrollBefore: before.scrollY, scrollAfter: after.scrollY };
        }
      );
      const workspace = await withPage(
        "carol",
        { viewport: viewportFor("390x844"), lang: "en", theme: "light" },
        async (page, diag) => {
          const target = state.tasks.pendingQuorumPartial;
          // Legacy approval form focus/refresh contract now lives under the
          // explicit ?legacy=1 fallback; native input/focus retention is
          // covered by the Stage 3A checks.
          await goto(page, { task: target.taskId, approval: target.approvalId, project: "P9", lang: "en", theme: "light", legacy: true });
          await waitForLegacy(page);
          await page.waitForFunction(
            () => {
              const card = document.querySelector("#legacyApprovalSection");
              return Boolean(card && getComputedStyle(card).display !== "none" && card.getBoundingClientRect().height > 0 && document.querySelectorAll("#legacyApprovalSection button").length > 0);
            },
            { timeout: 20000 }
          );
          await settle(page, { waitMs: 900 });
          const accept = page.locator("#legacyApprovalSection button").filter({ hasText: /Accept/i }).first();
          await accept.scrollIntoViewIfNeeded();
          await accept.focus();
          const before = await page.evaluate(() => ({
            text: (document.activeElement || {}).innerText || "",
            inApproval: Boolean(document.activeElement && document.activeElement.closest("#legacyApprovalSection")),
            scrollY: Math.round(window.scrollY),
          }));
          assert(before.inApproval && /Accept/i.test(before.text), `Accept did not take focus: ${JSON.stringify(before)}`);
          await page.waitForTimeout(6300);
          const after = await page.evaluate(() => ({
            text: (document.activeElement || {}).innerText || "",
            inApproval: Boolean(document.activeElement && document.activeElement.closest("#legacyApprovalSection")),
            scrollY: Math.round(window.scrollY),
            title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
            legacyMode: document.body.classList.contains("legacy-mode"),
            approvalText: (document.querySelector("#legacyApprovalSection") || {}).innerText || "",
          }));
          assert(after.inApproval && /Accept/i.test(after.text), `focus lost from Accept after auto-refresh: ${JSON.stringify({ before, after })}`);
          assert(Math.abs(after.scrollY - before.scrollY) <= 2, `workspace scroll changed across auto-refresh: ${before.scrollY} -> ${after.scrollY}`);
          assert(after.legacyMode && after.approvalText.includes(target.approvalId), `legacy workspace context after refresh: ${JSON.stringify({ legacyMode: after.legacyMode, hasApproval: after.approvalText.includes(target.approvalId) })}`);
          assert(decisionPosts(diag).length === 0, "auto-refresh submitted a workspace decision");
          const approval = await approvalFromApi(page, target.approvalId);
          assert(approval.body.state === "PENDING", `workspace approval state after refresh ${approval.body.state}`);
          return { focusedControl: after.text.trim().slice(0, 40), scrollBefore: before.scrollY, scrollAfter: after.scrollY };
        }
      );
      const create = await withPage(
        "carol",
        { viewport: viewportFor("1440x900"), lang: "en", theme: "light" },
        async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await page.waitForTimeout(600);
          const requirement = "Update footer copy in web/index.html only; verify with AC01.";
          await page.locator(WIZ.requirement).click();
          await page.locator(WIZ.requirement).fill(requirement);
          await page.locator(WIZ.requirement).focus();
          const before = await page.evaluate(() => ({
            value: document.querySelector("#wizardRequirement")?.value || "",
            focused: document.activeElement?.id || "",
            step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
            scrollY: Math.round(window.scrollY),
          }));
          assert(before.focused === "wizardRequirement", `textarea focus lost before wait: ${before.focused}`);
          await page.waitForTimeout(6300);
          const after = await page.evaluate(() => ({
            value: document.querySelector("#wizardRequirement")?.value || "",
            focused: document.activeElement?.id || "",
            step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
            scrollY: Math.round(window.scrollY),
          }));
          assert(after.focused === "wizardRequirement", `textarea focus lost across auto-refresh: ${JSON.stringify({ before, after })}`);
          assert(after.value === requirement, `textarea value changed across auto-refresh: ${JSON.stringify(after.value)}`);
          assert(after.step === "1", `wizard auto-advanced across refresh: step ${after.step}`);
          assert(Math.abs(after.scrollY - before.scrollY) <= 2, `create scroll changed: ${before.scrollY} -> ${after.scrollY}`);
          assert(taskPosts(diag).length === 0, "auto-refresh created a task");
          return { focused: after.focused, valuePreserved: after.value === requirement, step: after.step };
        }
      );
      return { needs, workspace, create };
    }
  );

  await runCheck(
    "A15",
    "URL allowlist drops unknown params and strips scenario/step on leave; UTC Created/Updated labels are explicit; console notice is a polite live region; 1024 New-task has an accessible name; Escape in project input does not exit workspace",
    "P1",
    async () => {
      const main = await withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        const allowed = new Set(["task", "approval", "project", "view", "step", "scenario", "lang", "theme", "legacy"]);
        // Unknown query params must never be copied into the synced URL.
        await page.goto(
          `${state.webUrl}/?view=needs&project=P9&lang=en&theme=light&foo=bar&utm_source=check&utm_medium=x`,
          { waitUntil: "domcontentloaded" }
        );
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await page.waitForFunction(
          () => !new URLSearchParams(location.search).has("foo") && !new URLSearchParams(location.search).has("utm_source"),
          { timeout: 10000 }
        );
        const cleanedNeeds = await page.evaluate(() => ({
          url: location.href,
          params: Array.from(new URLSearchParams(location.search).keys()),
          rows: Array.from(document.querySelectorAll("[data-needs-row]")).map((row) => ({
            approvalId: row.getAttribute("data-approval-id"),
            text: row.innerText || "",
          })),
        }));
        assert(cleanedNeeds.params.every((key) => allowed.has(key)), `unexpected params kept: ${cleanedNeeds.params}`);
        const createdRow = cleanedNeeds.rows.find((row) => row.approvalId === "approval-5");
        assert(createdRow, "approval-5 row missing");
        assert(
          /Created 2026-12-24 08:08 UTC/.test(createdRow.text),
          `Needs queue row should be labelled Created + UTC from approval.createdAt: ${createdRow.text.slice(0, 260)}`
        );
        assert(
          cleanedNeeds.rows.every((row) => /(Created|Updated) \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC/.test(row.text)),
          "Needs rows missing explicit UTC time label"
        );
        // In-progress rows use task.updatedAt -> Updated + UTC.
        await page.locator(SELECTORS.nav("progress")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "in-progress"), state);
        await settle(page, { waitMs: 500 });
        const progressRows = await page.evaluate(() =>
          Array.from(document.querySelectorAll("[data-task-row]")).map((row) => row.innerText || "")
        );
        assert(progressRows.length === 2, `progress rows ${progressRows.length}`);
        assert(
          progressRows.every((text) => /Updated \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC/.test(text)),
          `task rows should be labelled Updated + UTC: ${JSON.stringify(progressRows.map((t) => t.slice(0, 160)))}`
        );
        // Overview generated-at is explicit UTC.
        await page.locator(SELECTORS.nav("overview")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "overview"), state);
        await settle(page, { waitMs: 450 });
        const generatedAt = await page.locator(SELECTORS.overviewGeneratedAt).innerText();
        assert(/Generated at 2026-12-24 08:09 UTC/.test(generatedAt), `overview generatedAt: ${generatedAt}`);
        // Wizard query hooks allowlist: keep scenario/step while in create, strip unknown params; leaving create strips scenario/step.
        await page.goto(
          `${state.webUrl}/?view=create&scenario=dual-approval&step=2&project=P9&lang=en&theme=light&evil=1`,
          { waitUntil: "domcontentloaded" }
        );
        await showAdvancedWizard(page);
        await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step2-pack"), state);
        await page.waitForFunction(
          () => {
            const params = new URLSearchParams(location.search);
            return !params.has("evil") && params.get("scenario") === "dual-approval" && params.get("step") === "2";
          },
          { timeout: 10000 }
        );
        const createUrl = await page.evaluate(() => ({
          url: location.href,
          params: Array.from(new URLSearchParams(location.search).keys()),
        }));
        assert(createUrl.params.every((key) => allowed.has(key)), `create kept unknown params: ${createUrl.params}`);
        await page.locator(SELECTORS.nav("needs")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await page.waitForFunction(
          () => {
            const params = new URLSearchParams(location.search);
            return !params.has("scenario") && !params.has("step");
          },
          { timeout: 10000 }
        );
        const afterLeave = await page.evaluate(() => ({
          url: location.href,
          params: Array.from(new URLSearchParams(location.search).keys()),
        }));
        assert(afterLeave.params.every((key) => allowed.has(key)), `leave kept unknown params: ${afterLeave.params}`);
        // Workspace: UTC labels, skip-link target, Escape in project input must not exit the workspace.
        await page.locator(SELECTORS.nav("needs")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await page.locator(SELECTORS.reviewNeeds(state.tasks.pendingQuorumPartial.approvalId)).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await settle(page, { waitMs: 800 });
        const workspace = await page.evaluate(() => {
          const text = (document.querySelector("#consoleView") || {}).innerText || "";
          const skip = document.querySelector(".ac-skip-link");
          return {
            url: location.href,
            hasUtc: /UTC/.test(text),
            timeSamples: (text.match(/\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC/g) || []).slice(0, 5),
            skipHref: skip ? skip.getAttribute("href") : null,
            skipTarget: skip ? Boolean(document.querySelector(skip.getAttribute("href"))) : false,
            mainTabindex: document.querySelector("#consoleMain")?.getAttribute("tabindex"),
            notice: (() => {
              const n = document.querySelector("#consoleNotice");
              return n
                ? { role: n.getAttribute("role"), live: n.getAttribute("aria-live"), hidden: n.hidden }
                : null;
            })(),
          };
        });
        assert(workspace.hasUtc, `workspace time labels not UTC: ${JSON.stringify(workspace.timeSamples)}`);
        assert(
          ["#consoleMain", "#consoleWorkspace"].includes(workspace.skipHref) &&
            workspace.skipTarget &&
            workspace.mainTabindex === "-1",
          `workspace skip-link invalid: ${JSON.stringify(workspace)}`
        );
        // Stage 8: project input is in the profile/workspace menu; Escape closes
        // the menu and returns focus to its trigger without leaving the workspace.
        await openProfileMenu(page);
        const projectInput = page.locator(SELECTORS.projectInput);
        await projectInput.focus();
        await page.keyboard.press("Escape");
        await page.waitForTimeout(350);
        const afterEscape = await page.evaluate(() => ({
          url: location.href,
          title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
          focused: document.activeElement?.id || "",
          body: document.body.className,
        }));
        assert(afterEscape.url.includes("task=") && afterEscape.body.includes("console-workspace"), `Escape in project input exited workspace: ${JSON.stringify(afterEscape)}`);
        assert(["consoleProject", "consoleProfileMenuButton"].includes(afterEscape.focused), `Escape did not close menu / return focus: ${afterEscape.focused}`);
        // Clear-prefs notice proves the live region announces a state change.
        await goto(page, { view: "settings", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "settings"), state);
        await settle(page, { waitMs: 450 });
        await page.locator("#consoleClearPrefs").click();
        await page.waitForFunction(
          () => {
            const n = document.querySelector("#consoleNotice");
            return Boolean(n && !n.hidden && getComputedStyle(n).display !== "none" && (n.innerText || "").trim().length > 3);
          },
          { timeout: 8000 }
        );
        const notice = await page.evaluate(() => {
          const n = document.querySelector("#consoleNotice");
          return { role: n.getAttribute("role"), live: n.getAttribute("aria-live"), hidden: n.hidden, text: (n.innerText || "").trim() };
        });
        assert(notice.role === "status" && notice.live === "polite", `#consoleNotice not polite status: ${JSON.stringify(notice)}`);
        assert(/cleared|reset|storage|settings/i.test(notice.text), `clear-prefs notice text: ${notice.text}`);
        assert(writeRequests(diag).length === 0, `A15 wrote API: ${JSON.stringify(writeRequests(diag))}`);
        return {
          cleanedNeedsParams: cleanedNeeds.params,
          createdRowTime: createdRow.text.match(/Created [^|]*UTC/)?.[0] || null,
          generatedAt,
          createParams: createUrl.params,
          afterLeaveParams: afterLeave.params,
          workspaceTimeSamples: workspace.timeSamples,
          notice,
        };
      });
      const compact = await withPage("carol", { viewport: viewportFor("1024x768"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 500 });
        const newTask = page.getByRole("button", { name: /new task/i });
        assert((await newTask.count()) >= 1, "1024 New-task button has no accessible name");
        const info = await page.evaluate(() => {
          const b = document.querySelector("#consoleNewTask");
          return {
            ariaLabel: b?.getAttribute("aria-label") || "",
            title: b?.getAttribute("title") || "",
            visible: Boolean(b && b.getBoundingClientRect().width > 0 && b.getBoundingClientRect().height > 0),
            viewport: [window.innerWidth, window.innerHeight],
          };
        });
        assert(info.visible && info.ariaLabel.trim().length > 0, `1024 New task control info: ${JSON.stringify(info)}`);
        return { ariaLabel: info.ariaLabel, visible: info.visible, viewport: info.viewport };
      });
      return { main, compact };
    }
  );

  await runCheck(
    "A16",
    "Project switch (P9↔P10) and trusted-header actor switch refresh overview/Needs with no stale identity, queue or metrics",
    "P1",
    async () => {
      return withPage("operator", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        const readOverview = () =>
          page.evaluate(() => ({
            url: location.href,
            identity: (document.querySelector("#consoleIdentity") || {}).textContent || "",
            tasks: (document.querySelector('[data-metric="tasks"] .ac-metric-value') || {}).textContent?.trim() || "",
            note: (document.querySelector("#consoleOverview") || {}).innerText || "",
            empties: Array.from(document.querySelectorAll("[data-empty]"))
            .filter((node) => {
              const style = getComputedStyle(node);
              return style.display !== "none" && style.visibility !== "hidden" && !node.closest("[hidden]") && node.getBoundingClientRect().height > 0;
            })
            .map((node) => node.getAttribute("data-empty")),
          }));
        await goto(page, { view: "overview", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "overview"), state);
        await settle(page, { waitMs: 500 });
        const operatorP9 = await readOverview();
        assert(/operator@example\.com/.test(operatorP9.identity), `operator identity: ${operatorP9.identity}`);
        assert(/Approver access: no/i.test(operatorP9.note), "operator should not have approver access");
        assert(operatorP9.tasks === "7", `operator P9 tasks ${operatorP9.tasks}`);
        // Project switch P9 -> P10 -> P9 via the real profile-menu project input.
        await switchProjectViaMenu(page, "P10");
        await page.waitForFunction(
          () =>
            new URLSearchParams(location.search).get("project") === "P10" &&
            Boolean(document.querySelector("#consoleOverview")) &&
            (document.querySelector('[data-metric="tasks"] .ac-metric-value') || {}).textContent?.trim() === "0",
          { timeout: 15000 }
        );
        await settle(page, { waitMs: 600 });
        const operatorP10 = await readOverview();
        assert(operatorP10.tasks === "0", `operator P10 tasks ${operatorP10.tasks}`);
        assert(operatorP10.empties.includes("overview"), `P10 overview empty missing: ${JSON.stringify(operatorP10.empties)}`);
        assert(!/Fix the login page|Update footer copy/.test(operatorP10.note), "P9 tasks leaked into P10 overview");
        await switchProjectViaMenu(page, "P9");
        await page.waitForFunction(
          () =>
            new URLSearchParams(location.search).get("project") === "P9" &&
            (document.querySelector('[data-metric="tasks"] .ac-metric-value') || {}).textContent?.trim() === "7",
          { timeout: 15000 }
        );
        await settle(page, { waitMs: 500 });
        const operatorBack = await readOverview();
        assert(operatorBack.tasks === "7", `operator back P9 tasks ${operatorBack.tasks}`);
        // Actor switch through the trusted-header proxy identity: carol is a P9 approver.
        await page.context().setExtraHTTPHeaders({ ...state.actors.carol.headers });
        await page.reload({ waitUntil: "domcontentloaded" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "overview"), state);
        await settle(page, { waitMs: 700 });
        const carolOverview = await readOverview();
        assert(/carol@example\.com/.test(carolOverview.identity), `carol identity: ${carolOverview.identity}`);
        assert(/P9:approver/.test(carolOverview.identity), `carol roles: ${carolOverview.identity}`);
        assert(/Approver access: yes/i.test(carolOverview.note), "carol overview should show approver access yes");
        assert(carolOverview.tasks === "7", `carol tasks ${carolOverview.tasks}`);
        await page.locator(SELECTORS.nav("needs")).click();
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 700 });
        const carolNeeds = await page.evaluate(() => ({
          identity: (document.querySelector("#consoleIdentity") || {}).textContent || "",
          pending: (document.querySelector("#consolePendingIndicator") || {}).textContent || "",
          rows: document.querySelectorAll("[data-needs-row]").length,
        }));
        assert(carolNeeds.rows === 3, `carol needs rows ${carolNeeds.rows}`);
        assert(/Needs you: 3|待你处理：3/.test(carolNeeds.pending), `carol pending ${carolNeeds.pending}`);
        assert(/carol@example\.com/.test(carolNeeds.identity), `carol needs identity ${carolNeeds.identity}`);
        // Switch back to operator: no stale carol identity/queue may survive.
        await page.context().setExtraHTTPHeaders({ ...state.actors.operator.headers });
        await page.goto(urlFor(state, { view: "needs", project: "P9", lang: "en", theme: "light" }), {
          waitUntil: "domcontentloaded",
        });
        await waitForConsole(page);
        await page.waitForFunction(
          () =>
            (document.querySelector("#consoleIdentity") || {}).textContent?.includes("operator@example.com") &&
            document.querySelectorAll("[data-needs-row]").length === 0 &&
            document.querySelectorAll("#consoleView [data-empty]").length > 0,
          { timeout: 20000 }
        );
        await settle(page, { waitMs: 500 });
        const operatorNeeds = await page.evaluate(() => ({
          identity: (document.querySelector("#consoleIdentity") || {}).textContent || "",
          pending: (document.querySelector("#consolePendingIndicator") || {}).textContent || "",
          rows: document.querySelectorAll("[data-needs-row]").length,
          empties: Array.from(document.querySelectorAll("#consoleView [data-empty]")).map((node) => node.getAttribute("data-empty")),
          text: (document.querySelector("#consoleView") || {}).innerText || "",
        }));
        assert(/operator@example\.com/.test(operatorNeeds.identity), `operator identity after switch: ${operatorNeeds.identity}`);
        assert(operatorNeeds.rows === 0, `stale needs rows for operator: ${operatorNeeds.rows}`);
        assert(operatorNeeds.empties.includes("needs"), `operator empty needs missing: ${JSON.stringify(operatorNeeds.empties)}`);
        assert(!/Correct timeline query boundary|Harden the login page/.test(operatorNeeds.text), "stale P9 approval rows leaked to operator");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "actor/project switch wrote or decided");
        return {
          operatorP9: { tasks: operatorP9.tasks, identity: operatorP9.identity },
          operatorP10: { tasks: operatorP10.tasks, empties: operatorP10.empties },
          carolOverview: { identity: carolOverview.identity, note: carolOverview.note.slice(-80) },
          carolNeedsRows: carolNeeds.rows,
          operatorNeedsRows: operatorNeeds.rows,
          actorSwitchMode: "trusted-header proxy identity switch via reload (dev-mode in-page actor selector not available in this fixture)",
        };
      });
    }
  );

  // Detect the Stage 1B wizard once; used by 1B layout/axe and golden-path
  // checks below. Stage 1A-only runs (`--stage 1a`) skip 1B entirely.
  let wizardProbe = { found: [], createMode: false };
  let wizardAvailable = false;
  if (STAGE !== "1a") {
    wizardProbe = await withPage(
      "carol",
      { viewport: viewportFor("1440x900"), lang: "en", theme: "light" },
      async (page, diag) => {
        await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
        await settle(page, { waitMs: 1200 });
        const probe = await page.evaluate(() => {
          const found = ["#consoleWizard", "#wizardSwitchAdvanced"].filter(
            (selector) => document.querySelector(selector)
          );
          return { found, url: location.href };
        });
        return { ...probe, pageErrors: diag.pageErrors, httpErrors: diag.httpErrors };
      }
    );
    wizardAvailable = wizardProbe.found.length === 2 && wizardProbe.pageErrors.length === 0;
    assert(wizardAvailable, `Stage 1B wizard unavailable: ${JSON.stringify(wizardProbe)}`);
  }

  /* ---------------------------------------------------------------------
   * C. Layout / overflow / touch targets (focused subset; capture covers full matrix)
   * ------------------------------------------------------------------- */
  if (!SKIP_LAYOUT) {
    const layoutCases = [];
    for (const screen of STAGE_1A_SCREENS) {
      for (const [vp, theme, lang] of [
        ["1440x900", "light", "en"],
        ["1024x768", "light", "en"],
        ["390x844", "light", "en"],
        ["390x844", "dark", "zh"],
      ]) {
        layoutCases.push({ screen, vp, theme, lang });
      }
    }
    if (wizardAvailable) {
      for (const screen of STAGE_1B_SCREENS) {
        for (const [vp, theme, lang] of [
          ["1440x900", "light", "en"],
          ["1024x768", "light", "en"],
          ["390x844", "dark", "zh"],
        ]) {
          layoutCases.push({ screen, vp, theme, lang });
        }
      }
    }
    await runCheck(
      "L01",
      `Layout audit (${layoutCases.length} views): no horizontal overflow, no clipped primary controls, 44px mobile touch targets`,
      "P0",
      async () => {
        const failures = [];
        const reports = [];
        for (const testCase of layoutCases) {
          const { screen, vp, theme, lang } = testCase;
          await withPage(
            screen.actor,
            { viewport: viewportFor(vp), lang, theme },
            async (page) => {
              await goto(page, { ...screenQuery({ ...screen, lang, theme }, state), lang, theme });
              await prepareScreenForAudit(page, screen, { lang });
              await waitForScreen(page, screen, state);
              await settle(page, { waitMs: 350 });
              const audit = await layoutAudit(page);
              const record = {
                screen: screen.name,
                viewport: vp,
                theme,
                lang,
                horizontalOverflow: audit.horizontalOverflow,
                overflowPx: audit.overflowPx,
                clippedControls: audit.clippedControls.length,
                primaryClipped: audit.primaryClipped,
                smallTargets: audit.smallTargets,
                smallConsoleTargets: audit.smallConsoleTargets,
                smallLegacyTargets: audit.smallLegacyTargets,
                focusables: audit.focusableCount,
                topbarOverlaps: audit.topbarOverlaps,
                contentLayout: audit.contentLayout,
              };
              reports.push(record);
              if (audit.horizontalOverflow) {
                failures.push(`${screen.name}/${vp}/${theme}/${lang}: horizontal overflow ${audit.overflowPx}px`);
              }
              if (audit.primaryClipped.length > 0) {
                failures.push(
                  `${screen.name}/${vp}/${theme}/${lang}: clipped primary controls ${JSON.stringify(audit.primaryClipped.map((c) => c.text || c.id || c.cls))}`
                );
              }
              if (audit.topbarOverlaps.length > 0) {
                failures.push(
                  `${screen.name}/${vp}/${theme}/${lang}: topbar control overlap ${JSON.stringify(audit.topbarOverlaps.map((o) => ({ a: o.a.text || o.a.id, b: o.b.text || o.b.id, w: o.overlap.width })))}`
                );
              }
              if (
                audit.contentLayout &&
                audit.contentLayout.hidden === false &&
                (!audit.contentLayout.fullWidth || !audit.contentLayout.leftAligned)
              ) {
                failures.push(
                  `${screen.name}/${vp}/${theme}/${lang}: console content not full-width / aligned (main=${JSON.stringify(audit.contentLayout.main)}, view=${JSON.stringify(audit.contentLayout.view)}, ratio=${audit.contentLayout.widthRatio})`
                );
              }
              if (vp === "390x844" && audit.smallConsoleTargets.length > 0) {
                failures.push(
                  `${screen.name}/${vp}/${theme}/${lang}: <44px console touch targets ${JSON.stringify(audit.smallConsoleTargets.map((c) => ({ text: c.text, id: c.id, w: c.rect.width, h: c.rect.height })))}`
                );
              }
            }
          );
        }
        layoutResults.push(...reports);
        assert(failures.length === 0, failures.join("; "));
        const mobileChecks = reports.filter((item) => item.viewport === "390x844");
        return {
          views: reports.length,
          mobileViews: mobileChecks.length,
          maxOverflowPx: Math.max(0, ...reports.map((item) => item.overflowPx)),
          consoleSmallTargetCount: reports.reduce((sum, item) => sum + item.smallConsoleTargets.length, 0),
          legacySmallTargetCount: reports.reduce((sum, item) => sum + item.smallLegacyTargets.length, 0),
          legacySmallTargetSample: reports
            .filter((item) => item.smallLegacyTargets.length > 0)
            .slice(0, 2)
            .map((item) => ({
              screen: item.screen,
              viewport: item.viewport,
              targets: item.smallLegacyTargets.slice(0, 6).map((c) => ({ id: c.id, text: c.text, w: c.rect.width, h: c.rect.height })),
            })),
          desktopSmallTargets: reports
            .filter((item) => item.viewport !== "390x844")
            .flatMap((item) => item.smallConsoleTargets.map((small) => `${item.screen}:${small.id || small.text}`)),
          topbarOverlapViews: reports.filter((item) => item.topbarOverlaps.length > 0).length,
          contentNotFullWidthViews: reports.filter(
            (item) => item.contentLayout && item.contentLayout.hidden === false && (!item.contentLayout.fullWidth || !item.contentLayout.leftAligned)
          ).length,
        };
      }
    );
  }

  /* ---------------------------------------------------------------------
   * D. axe-core on primary screens (gate: 0 critical/serious)
   * ------------------------------------------------------------------- */
  if (!SKIP_AXE) {
    const axeCases = [];
    for (const screen of STAGE_1A_SCREENS) {
      axeCases.push({ screen, vp: "1440x900", theme: "light", lang: "en" });
      axeCases.push({ screen, vp: "390x844", theme: "dark", lang: "zh" });
    }
    for (const screen of STAGE_1A_SCREENS.filter((item) => ["needs", "workspace", "empty", "settings"].includes(item.name))) {
      axeCases.push({ screen, vp: "1440x900", theme: "dark", lang: "zh" });
      axeCases.push({ screen, vp: "390x844", theme: "light", lang: "en" });
      axeCases.push({ screen, vp: "1024x768", theme: "light", lang: "en" });
    }
    if (wizardAvailable) {
      for (const screen of STAGE_1B_SCREENS) {
        axeCases.push({ screen, vp: "1440x900", theme: "light", lang: "en" });
        axeCases.push({ screen, vp: "390x844", theme: "dark", lang: "zh" });
        if (["create-step1", "create-step4-summary"].includes(screen.name)) {
          axeCases.push({ screen, vp: "1024x768", theme: "light", lang: "en" });
        }
      }
    }
    await runCheck(
      "X01",
      `axe-core scan (${axeCases.length} primary-screen runs): 0 critical, 0 serious`,
      "P0",
      async () => {
        const failures = [];
        for (const testCase of axeCases) {
          const { screen, vp, theme, lang } = testCase;
          await withPage(
            screen.actor,
            { viewport: viewportFor(vp), lang, theme },
            async (page) => {
              await goto(page, { ...screenQuery({ ...screen, lang, theme }, state), lang, theme });
              await prepareScreenForAudit(page, screen, { lang });
              await waitForScreen(page, screen, state);
              await settle(page, { waitMs: 350 });
              const result = await axeScan(page);
              const record = {
                screen: screen.name,
                viewport: vp,
                theme,
                lang,
                counts: result.counts,
                violations: result.violations.map((v) => ({
                  id: v.id,
                  impact: v.impact,
                  help: v.help,
                  nodeCount: v.nodeCount,
                  targets: v.nodes.map((n) => n.target),
                })),
                incomplete: result.incomplete.length,
                passes: result.passes,
              };
              axeResults.push(record);
              if (result.counts.critical > 0 || result.counts.serious > 0) {
                failures.push(
                  `${screen.name}/${vp}/${theme}/${lang}: critical=${result.counts.critical} serious=${result.counts.serious} ${JSON.stringify(record.violations.map((v) => `${v.id}:${v.impact}`))}`
                );
              }
            }
          );
        }
        const totals = { critical: 0, serious: 0, moderate: 0, minor: 0 };
        for (const result of axeResults) {
          for (const key of Object.keys(totals)) totals[key] += result.counts[key] || 0;
        }
        assert(failures.length === 0, failures.join("; "));
        return {
          runs: axeResults.length,
          totals,
          seriousOrCritical: 0,
          moderateViews: axeResults.filter((r) => r.counts.moderate > 0).length,
          minorViews: axeResults.filter((r) => r.counts.minor > 0).length,
          ruleIds: Array.from(new Set(axeResults.flatMap((r) => r.violations.map((v) => `${v.impact}:${v.id}`)))).sort(),
        };
      }
    );
  }

  /* ---------------------------------------------------------------------
   * E. Keyboard-only + IME smoke
   * ------------------------------------------------------------------- */
  await runCheck(
    "K01",
    "Keyboard-only: skip link, visible focus indicators, Tab reaches nav/Review, Enter opens workspace, Escape returns, no keyboard trap; Ctrl/Cmd+K reported if palette present",
    "P1",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page) => {
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 500 });
        await page.keyboard.press("Tab");
        const firstFocus = await page.evaluate(() => {
          const el = document.activeElement;
          const rect = el.getBoundingClientRect();
          const style = getComputedStyle(el);
          return {
            tag: el.tagName,
            cls: el.className,
            text: (el.innerText || "").trim().slice(0, 60),
            outline: `${style.outlineStyle} ${style.outlineWidth} ${style.boxShadow}`,
            rect: { x: rect.x, y: rect.y, w: rect.width, h: rect.height },
          };
        });
        assert(firstFocus.cls.includes("ac-skip-link"), `first Tab focus is not skip link: ${JSON.stringify(firstFocus)}`);
        await page.keyboard.press("Enter");
        const afterSkip = await page.evaluate(() => ({
          id: document.activeElement.id,
          tag: document.activeElement.tagName,
          activeWithinMain: Boolean(document.activeElement.closest("#consoleMain")),
        }));
        assert(afterSkip.id === "consoleMain" || afterSkip.activeWithinMain, `skip link did not focus main: ${JSON.stringify(afterSkip)}`);
        // Tab through visible controls; collect focus order + visible focus styles.
        const order = [];
        let foundReview = false;
        for (let i = 0; i < 70; i += 1) {
          await page.keyboard.press("Tab");
          const entry = await page.evaluate(() => {
            const el = document.activeElement;
            if (!el || el === document.body) return null;
            const rect = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            return {
              tag: el.tagName,
              id: el.id || null,
              cls: typeof el.className === "string" ? el.className : "",
              nav: el.getAttribute("data-nav"),
              action: el.getAttribute("data-action"),
              approvalId: el.getAttribute("data-approval-id"),
              text: (el.innerText || el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().slice(0, 70),
              visible: rect.width > 0 && rect.height > 0,
              inViewportX: rect.left >= -1 && rect.right <= window.innerWidth + 1,
              focusStyle: `${style.outlineStyle} ${style.outlineWidth} ${style.boxShadow}`,
              outlineStyle: style.outlineStyle,
              outlineWidth: style.outlineWidth,
              boxShadow: style.boxShadow,
              focusVisible: el.matches(":focus-visible"),
            };
          });
          if (!entry) continue;
          order.push(entry);
          if (entry.action === "review" && entry.text.startsWith("Review")) {
            foundReview = true;
            break;
          }
        }
        assert(foundReview, `Tab did not reach a Review button within 70 stops; saw ${JSON.stringify(order.map((e) => e.text || e.id).slice(0, 20))}`);
        const rowFocus = order[order.length - 1];
        assert(rowFocus.visible && rowFocus.inViewportX, `focused control not visible/in viewport: ${JSON.stringify(rowFocus)}`);
        const focusVisibleCount = order.filter((entry) => entry.focusVisible).length;
        assert(focusVisibleCount >= Math.min(2, order.length), `too few :focus-visible matches: ${focusVisibleCount}/${order.length}`);
        // Every keyboard-focused primary control should have a non-none outline or shadow.
        const noIndicator = order.filter((entry) => {
          if (!entry.focusVisible) return false;
          const hasOutline =
            entry.outlineStyle !== "none" && parseFloat(entry.outlineWidth || "0") > 0;
          const hasShadow = entry.boxShadow && entry.boxShadow !== "none";
          return !hasOutline && !hasShadow;
        });
        assert(noIndicator.length === 0, `focus-visible controls without indicator: ${JSON.stringify(noIndicator)}`);
        // Enter on the focused Review opens workspace (no decision).
        await page.keyboard.press("Enter");
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "workspace"), state);
        await settle(page, { waitMs: 700 });
        const ws = await page.evaluate(() => ({
          title: (document.querySelector("#consoleWorkspaceTitle") || {}).textContent || "",
          backFocused: document.activeElement?.id || null,
        }));
        assert(ws.title.length > 0 && ws.title !== "No task", `keyboard workspace title ${ws.title}`);
        await page.keyboard.press("Escape");
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 400 });
        assert(!page.url().includes("task="), "Escape did not return to list");
        // Nav by keyboard: reload, Tab to In progress nav, Enter.
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 400 });
        let foundNav = false;
        for (let i = 0; i < 60; i += 1) {
          await page.keyboard.press("Tab");
          const nav = await page.evaluate(() => document.activeElement?.getAttribute?.("data-nav") || null);
          if (nav === "in-progress") {
            foundNav = true;
            break;
          }
        }
        assert(foundNav, "Tab did not reach In progress nav");
        await page.keyboard.press("Enter");
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "in-progress"), state);
        const viewNow = await page.evaluate(() => document.querySelector("#consoleView")?.getAttribute("data-view"));
        assert(viewNow === "progress", `keyboard nav view ${viewNow}`);
        // Command palette (if implemented): try Ctrl/Cmd+K and report honestly.
        await page.keyboard.press(process.platform === "darwin" ? "Meta+K" : "Control+K");
        await settle(page, { waitMs: 300 });
        const palette = await page.evaluate(() => {
          const dialogs = Array.from(document.querySelectorAll('[role="dialog"], dialog[open]'));
          return {
            dialogs: dialogs.length,
            focused: document.activeElement?.id || document.activeElement?.tagName || null,
            input: Boolean(document.querySelector('[role="dialog"] input, dialog[open] input')),
          };
        });
        return {
          skipLink: firstFocus,
          focusStops: order.length,
          focusVisibleCount,
          keyboardReview: rowFocus.text,
          workspaceTitle: ws.title,
          escapeReturned: true,
          navKeyboard: true,
          commandPalette: palette.dialogs > 0 || palette.input ? palette : { present: false, note: "No command palette in Stage 1A implementation; not required by task-119 deliverables" },
        };
      });
    }
  );

  await runCheck(
    "K02",
    "IME-safe: composition input in the project field does not navigate/switch project prematurely and typing does not trigger single-key shortcuts",
    "P1",
    async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        await settle(page, { waitMs: 400 });
        // Stage 8: the project field lives in the profile/workspace menu.
        await openProfileMenu(page);
        const projectInput = page.locator(SELECTORS.projectInput);
        await projectInput.click();
        await projectInput.fill("");
        let imeSupported = true;
        let compositionValue = null;
        try {
          const cdp = await page.context().newCDPSession(page);
          await cdp.send("Input.imeSetComposition", {
            text: "P1",
            selectionStart: 2,
            selectionEnd: 2,
          });
          await settle(page, { waitMs: 250 });
          compositionValue = await projectInput.inputValue();
          await cdp.send("Input.insertText", { text: "P10" });
          await cdp.send("Input.imeSetComposition", {
            text: "",
            selectionStart: 0,
            selectionEnd: 0,
          });
          await settle(page, { waitMs: 250 });
          await cdp.detach().catch(() => {});
        } catch (error) {
          imeSupported = false;
          compositionValue = `CDP unavailable: ${String(error)}`;
        }
        // While composing/typing, URL/view must not change before Enter/change.
        const during = await page.evaluate(() => ({
          url: location.href,
          view: document.querySelector("#consoleView")?.getAttribute("data-view"),
          needsRows: document.querySelectorAll("[data-needs-row]").length,
        }));
        assert(during.url.includes("project=P9") || !during.url.includes("project="), `premature project switch: ${during.url}`);
        assert(during.view === "needs" && during.needsRows === 3, `view changed during IME: ${JSON.stringify(during)}`);
        // Type normal characters; single-key shortcuts must not fire.
        await projectInput.fill("");
        await projectInput.pressSequentially("P9");
        const afterTyping = await page.evaluate(() => ({
          url: location.href,
          value: document.querySelector("#consoleProject")?.value,
          view: document.querySelector("#consoleView")?.getAttribute("data-view"),
        }));
        assert(afterTyping.view === "needs", `typing triggered view change: ${JSON.stringify(afterTyping)}`);
        assert(writeRequests(diag).length === 0, `IME typing writes: ${JSON.stringify(writeRequests(diag))}`);
        return {
          imeSupported,
          compositionValue,
          during,
          afterTyping,
          note: imeSupported
            ? "CDP IME composition set/cleared on #consoleProject; no navigation/project switch occurred while composing."
            : "CDP IME unavailable; basic typing/no-shortcut check only.",
        };
      });
    }
  );

  /* ---------------------------------------------------------------------
   * F. Stage 1B wizard (only when task-121 has landed)
   * ------------------------------------------------------------------- */
  async function waitWorkspaceAfterCreate(page) {
    await page.waitForFunction(
      () => {
        const params = new URLSearchParams(location.search);
        const title = document.querySelector("#consoleWorkspaceTitle");
        return Boolean(
          params.get("task") &&
            document.body.classList.contains("console-workspace") &&
            title &&
            (title.textContent || "").trim().length > 0
        );
      },
      { timeout: 25000 }
    );
    await settle(page, { waitMs: 1200 });
    return new URL(page.url()).searchParams.get("task");
  }
  async function confirmCreate(page) {
    const confirm = page.locator(WIZ.confirmCreate);
    await confirm.check();
    await page.waitForFunction(
      () => {
        const box = document.querySelector("#wizardConfirmCreate");
        const button = document.querySelector("#wizardCreateButton");
        return Boolean(box && box.checked && button && !button.disabled);
      },
      { timeout: 10000 }
    );
  }
  async function waitStep4Ready(page) {
    await waitWizardPanel(page, 4);
    await page.waitForFunction(
      () => /N10/.test((document.querySelector("#wizardSummary") || {}).innerText || ""),
      { timeout: 15000 }
    );
    await page.waitForTimeout(350);
  }
  async function runCreateErrorRetentionCheck({ id, name, mode, status, expectedCode, errorPattern, expectedHttpStatus }) {
    await runCheck(id, name, "P1", async () => {
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
        await page.route("**/api/v1/tasks", (route) => {
          if (route.request().method() !== "POST") return route.continue();
          if (mode === "network") return route.abort("failed");
          return route.fulfill({
            status,
            contentType: "application/json",
            body: JSON.stringify({
              code: expectedCode,
              message: mode === "400" ? "invalid request payload" : "forbidden for this actor",
            }),
          });
        });
        await goto(page, { view: "create", scenario: "dual-approval", step: 4, project: "P9", lang: "en", theme: "light" });
        await showAdvancedWizard(page);
        await prepareWizardScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step4-summary"), { lang: "en" });
        await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step4-summary"), state);
        await page.waitForTimeout(500);
        const before = await page.evaluate(() => {
          const draftKey = Object.keys(localStorage).find(
            (key) => key.startsWith("ac.ui.v1.") && key.endsWith(".draft")
          );
          let draft = null;
          try {
            draft = draftKey ? JSON.parse(localStorage.getItem(draftKey)) : null;
          } catch {
            draft = null;
          }
          return {
            key: document.querySelector("#wizardClientTaskId")?.value || "",
            keyPreview: (document.querySelector("#wizardKeyPreview") || {}).innerText || "",
            requirement: document.querySelector("#wizardRequirement")?.value || "",
            summary: (document.querySelector("#wizardSummary") || {}).innerText || "",
            goalJson: document.querySelector("#wizardGoalJson")?.value || "",
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
            draftKey,
            draft: draft?.value || null,
          };
        });
        assert(before.key && before.goalJson.includes("instructionRef"), "precondition missing key/goal JSON");
        await page.locator(WIZ.createButton).click();
        await page.waitForFunction(
          (expected) => {
            const box = document.querySelector("#wizardCreateError");
            return Boolean(
              box &&
                box.getAttribute("data-create-error-code") === expected &&
                box.getBoundingClientRect().height > 0
            );
          },
          expectedCode,
          { timeout: 15000 }
        );
        await page.waitForTimeout(500);
        const after = await page.evaluate(() => {
          const draftKey = Object.keys(localStorage).find(
            (key) => key.startsWith("ac.ui.v1.") && key.endsWith(".draft")
          );
          let draft = null;
          try {
            draft = draftKey ? JSON.parse(localStorage.getItem(draftKey)) : null;
          } catch {
            draft = null;
          }
          const err = document.querySelector("#wizardCreateError");
          return {
            url: location.href,
            code: err?.getAttribute("data-create-error-code") || "",
            text: err?.innerText || "",
            role: err?.getAttribute("role") || "",
            focused: document.activeElement?.id || "",
            key: document.querySelector("#wizardClientTaskId")?.value || "",
            keyPreview: (document.querySelector("#wizardKeyPreview") || {}).innerText || "",
            requirement: document.querySelector("#wizardRequirement")?.value || "",
            summary: (document.querySelector("#wizardSummary") || {}).innerText || "",
            goalJson: document.querySelector("#wizardGoalJson")?.value || "",
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
            step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
            createDisabled: document.querySelector("#wizardCreateButton")?.disabled,
            newKeyButton: Boolean(document.querySelector("#wizardNewClientTaskId")),
            retryButton: Boolean(document.querySelector("#wizardCreateError [data-action='wizard-create-task']")),
            draftKey,
            draft: draft?.value || null,
          };
        });
        assert(after.code === expectedCode, `error code ${after.code} (expected ${expectedCode})`);
        assert(errorPattern.test(after.text), `error text missing expected explanation: ${after.text.slice(0, 300)}`);
        assert(after.role === "alert", `create error role=${after.role}`);
        assert(after.focused === "wizardCreateError", `create error block not focused: ${after.focused}`);
        assert(after.key === before.key, "clientTaskId changed on create error");
        assert(after.keyPreview === before.keyPreview, "key preview changed on create error");
        assert(after.requirement === before.requirement, "requirement lost on create error");
        assert(after.goalJson === before.goalJson, "Goal JSON lost on create error");
        assert(after.summary === before.summary, "summary lost on create error");
        assert(after.confirm === true, "confirm checkbox did not stay checked on create error");
        assert(after.step === "4", `step changed after create error: ${after.step}`);
        assert(after.createDisabled === false && after.retryButton === true, "retry control not available");
        if (expectedCode !== "KEY_REUSED") assert(after.newKeyButton === false, "new-key fix should only appear for KEY_REUSED");
        assert(!after.url.includes("task="), "workspace opened despite create error");
        assert(after.draftKey === before.draftKey && after.draftKey, "draft key disappeared on create error");
        assert(
          after.draft &&
            after.draft.clientTaskId === before.key &&
            after.draft.requirement === before.requirement &&
            JSON.stringify(after.draft.goal) === JSON.stringify(before.draft.goal),
          "localStorage draft did not preserve key/requirement/goal on create error"
        );
        assert(taskPosts(diag).length === 1, `expected one task POST before retry, got ${taskPosts(diag).length}`);
        if (mode === "network") {
          assert(
            diag.requestFailures.some((entry) => /api\/v1\/tasks/.test(entry.url) && /ERR_FAILED/.test(entry.error || "")),
            "expected simulated network failure not observed"
          );
        } else {
          assert(
            diag.httpErrors.some((entry) => entry.status === expectedHttpStatus && entry.url.includes("/api/v1/tasks")),
            `expected simulated ${expectedHttpStatus} not observed`
          );
        }
        assert(diag.pageErrors.length === 0, `pageErrors ${JSON.stringify(diag.pageErrors)}`);
        assert(decisionPosts(diag).length === 0, "unexpected decision POST during create error");
        // Retry with the same form/key after clearing the simulated fault.
        await page.unroute("**/api/v1/tasks");
        await page.locator("#wizardCreateError [data-action='wizard-create-task']").click();
        const createdTaskId = await waitWorkspaceAfterCreate(page);
        const posts = taskPosts(diag);
        assert(posts.length === 2, `expected 2 task POSTs (error + retry), got ${posts.length}`);
        const body = JSON.parse(posts[1].postData || "{}");
        assert(body.clientTaskId === before.key, `retry clientTaskId ${body.clientTaskId} vs ${before.key}`);
        assert(body.scenarioPackId === "dual-approval", `retry scenarioPackId ${body.scenarioPackId}`);
        const taskApi = await taskFromApi(page, createdTaskId);
        assert(taskApi.status === 200 && taskApi.body.phase === "QUEUED", `retry task ${taskApi.status}`);
        return {
          code: expectedCode,
          errorFocused: after.focused,
          keyPreserved: before.key,
          draftPreserved: true,
          confirmPreserved: true,
          retryCreatedTask: createdTaskId,
          taskPosts: posts.length,
        };
      });
    });
  }
  if (wizardAvailable) {
    await runCheck(
      "B01",
      "1B wizard shell: 4-step stepper, natural-language textarea/counter/examples/pack cards, no auto-compile before typing, no auto-create, advanced JSON/Goal JSON hidden by default",
      "P1",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await settle(page, { waitMs: 700 });
          assert(compilePosts(diag).length === 0, `auto-compile fired before typing: ${compilePosts(diag).length}`);
          assert(taskPosts(diag).length === 0, "auto-create fired before any input");
          const info = await page.evaluate(() => ({
            steps: Array.from(document.querySelectorAll("#consoleWizard [data-wizard-step]")).map((node) => node.getAttribute("data-wizard-step")),
            current: document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]')?.getAttribute("data-wizard-step"),
            requirement: document.querySelector("#wizardRequirement")?.value || "",
            examples: document.querySelectorAll("#wizardExamples [data-action='wizard-example']").length,
            packs: Array.from(document.querySelectorAll("#wizardScenarioCards [data-pack-id]")).map((node) => node.getAttribute("data-pack-id")).filter(Boolean),
            advancedOpen: Boolean(document.querySelector("#wizardAdvancedJson")?.open),
            visibleGoalJson: (() => {
              const textarea = document.querySelector("#wizardGoalJson");
              return Boolean(textarea && textarea.getBoundingClientRect().height > 0);
            })(),
            nextDisabled: document.querySelector("#wizardNext1")?.disabled,
          }));
          assert(JSON.stringify(info.steps) === JSON.stringify(["1", "2", "3", "4"]), `steps ${JSON.stringify(info.steps)}`);
          assert(info.current === "1", `current step ${info.current}`);
          assert(info.requirement === "", "requirement must start empty");
          assert(info.examples >= 2, `example count ${info.examples}`);
          assert(info.packs.includes("dual-approval") && info.packs.includes("controlled-fix"), JSON.stringify(info.packs));
          assert(info.advancedOpen === false, "advanced JSON open by default");
          assert(info.visibleGoalJson === false, "Goal JSON textarea visible by default");
          assert(info.nextDisabled === true, "Next enabled without a requirement");
          const goalJson = containsGoalJson(await visibleText(page));
          assert(goalJson.length === 0, `Goal JSON visible by default: ${JSON.stringify(goalJson)}`);
          return {
            steps: info.steps,
            exampleCount: info.examples,
            packs: Array.from(new Set(info.packs)),
            compileRequestsBeforeTyping: 0,
            taskPostsBeforeInput: 0,
            defaultGoalJsonVisible: false,
          };
        });
      }
    );

    await runCheck(
      "B02",
      "1B custom golden path (no JSON): English requirement → auto compile → step2 clause edit → recompile preserves edit → node N10 → summary → confirm → create → workspace; no auto-create; draft cleared + clientTaskId rotated",
      "P0",
      async () => {
        const requirement = WIZARD_REQUIREMENTS.en;
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await page.waitForTimeout(500);
          await fillRequirementAndCompile(page, "en");
          await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step1"), state);
          const step1 = await page.evaluate(() => ({
            count: (document.querySelector("#wizardRequirementCount") || {}).innerText || "",
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            visibleGoalJson: Boolean(document.querySelector("#wizardGoalJson") && document.querySelector("#wizardGoalJson").getBoundingClientRect().height > 0),
          }));
          assert(/Compiled:|已编译：/.test(step1.status), `compile status ${step1.status}`);
          assert(step1.count.includes("72"), `requirement counter ${step1.count}`);
          assert(step1.visibleGoalJson === false, "Goal JSON textarea visible on step1");
          assert(compilePosts(diag).length >= 1, "compile request missing");
          assert(taskPosts(diag).length === 0, "task created before any user create action");
          // Step 2: clauses, questions, preflight, inline clause edit, recompile.
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step2-clauses"), state);
          const step2 = await page.evaluate(() => ({
            groups: Array.from(document.querySelectorAll("[data-clause-group]")).map((node) => node.getAttribute("data-clause-group")),
            cards: document.querySelectorAll("[data-clause-card]").length,
            questions: (document.querySelector("#wizardQuestions") || {}).innerText || "",
            preflightErrors: document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]').length,
            visibleGoalJson: Boolean(document.querySelector("#wizardGoalJson") && document.querySelector("#wizardGoalJson").getBoundingClientRect().height > 0),
          }));
          assert(
            ["allow", "deny", "requirements", "acceptance"].every((group) => step2.groups.includes(group)),
            JSON.stringify(step2.groups)
          );
          assert(step2.cards >= 4, `clause cards ${step2.cards}`);
          assert(step2.preflightErrors === 0, `preflight errors ${step2.preflightErrors}`);
          assert(step2.visibleGoalJson === false, "Goal JSON visible on step2");
          await page.locator(WIZ.editClause("cand-1")).click();
          await page.waitForSelector(WIZ.clauseEditor, { timeout: 8000 });
          const editedCondition = "only inside workspace; edited by UI check";
          await page.locator(WIZ.clauseField("conditions")).fill(editedCondition);
          await page.locator(WIZ.saveClause).click();
          await page.waitForTimeout(450);
          assert(
            (await page.locator(WIZ.clauseCard("cand-1")).innerText()).includes(editedCondition),
            "clause edit not reflected in card"
          );
          const compilesBeforeRecompile = compilePosts(diag).length;
          await page.locator('[data-wizard-panel]:not([hidden]) #wizardRecompileButton').click();
          await page.waitForFunction(
            () => {
              const status = document.querySelector("#wizardCompileStatus");
              const next = document.querySelector("#wizardNext2");
              return Boolean(
                status &&
                  /Compiled:|已编译：/.test(status.innerText || "") &&
                  next &&
                  !next.disabled
              );
            },
            { timeout: 15000 }
          );
          await page.waitForTimeout(500);
          assert(compilePosts(diag).length > compilesBeforeRecompile, "recompile did not call GoalCompiler");
          assert(
            (await page.locator(WIZ.clauseCard("cand-1")).innerText()).includes(editedCondition),
            "edited clause lost after recompile"
          );
          assert(diag.httpErrors.filter((entry) => entry.url.includes("/goals/compile")).length === 0, "compile error during edit/recompile");
          // Step 3: nodes + policy.
          await page.locator(WIZ.next2).click();
          await waitWizardPanel(page, 3);
          await selectWizardHarness(page, "codex", { nodeId: "N10" });
          await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step3-node-policy"), state);
          const step3 = await page.evaluate(() => ({
            nodes: Array.from(document.querySelectorAll(".ac-node-card[data-node-id]")).map((node) => ({
              id: node.getAttribute("data-node-id"),
              online: node.getAttribute("data-node-online"),
              selected: node.getAttribute("data-node-selected"),
            })),
            policySource: document.querySelector("#wizardPolicyBox")?.getAttribute("data-policy-source"),
            nextDisabled: document.querySelector("#wizardNext3")?.disabled,
          }));
          const n10 = step3.nodes.find((node) => node.id === "N10");
          const n3 = step3.nodes.find((node) => node.id === "N3");
          assert(n10 && n10.online === "true" && n10.selected === "true", `N10 state ${JSON.stringify(n10)}`);
          assert(n3 && n3.online === "false", `N3 state ${JSON.stringify(n3)}`);
          assert(step3.nextDisabled === false, "Next disabled on step3");
          // Step 4: summary, no auto-create, confirm gate, create.
          await page.locator(WIZ.next3).click();
          await waitStep4Ready(page);
          await page.waitForTimeout(500);
          const step4 = await page.evaluate(() => ({
            summary: (document.querySelector("#wizardSummary") || {}).innerText || "",
            advancedOpen: Boolean(document.querySelector("#wizardAdvancedJson")?.open),
            visibleGoalJson: Boolean(document.querySelector("#wizardGoalJson") && document.querySelector("#wizardGoalJson").getBoundingClientRect().height > 0),
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
            createDisabled: document.querySelector("#wizardCreateButton")?.disabled,
          }));
          assert(step4.summary.includes(requirement), "summary missing requirement");
          assert(step4.summary.includes("path:web/index.html"), "summary missing allow path");
          assert(step4.summary.includes("path:ac/store.py"), "summary missing deny path");
          assert(step4.summary.includes("AC01"), "summary missing AC01");
          assert(step4.summary.includes("N10"), "summary missing node N10");
          assert(step4.advancedOpen === false && step4.visibleGoalJson === false, "advanced JSON visible by default on step4");
          assert(step4.confirm === false && step4.createDisabled === true, "create must be disabled before explicit confirmation");
          assert(taskPosts(diag).length === 0, "task POST before confirm/create click");
          const keyBefore = await page.locator(WIZ.clientTaskId).inputValue();
          await confirmCreate(page);
          assert(taskPosts(diag).length === 0, "task POST before Create click");
          await page.locator(WIZ.createButton).click();
          const createdTaskId = await waitWorkspaceAfterCreate(page);
          const posts = taskPosts(diag);
          assert(posts.length === 1, `expected exactly one POST /api/v1/tasks, got ${posts.length}`);
          const body = JSON.parse(posts[0].postData || "{}");
          assert(body.clientTaskId === keyBefore, `clientTaskId mismatch ${body.clientTaskId} vs ${keyBefore}`);
          assert(body.projectId === "P9" && body.nodeId === "N10", JSON.stringify({ projectId: body.projectId, nodeId: body.nodeId }));
          assert(body.goal?.instructionRef === requirement, `instructionRef ${body.goal?.instructionRef}`);
          const allow = (body.goal?.allow || []).find((clause) => clause.objectRef === "path:web/index.html");
          const deny = (body.goal?.deny || []).find((clause) => clause.objectRef === "path:ac/store.py");
          assert(allow, "created allow clause missing path:web/index.html");
          assert(Array.isArray(allow.conditions) && allow.conditions.includes(editedCondition), `edited conditions not in create body: ${JSON.stringify(allow.conditions)}`);
          assert(deny, "created deny clause missing path:ac/store.py");
          assert((body.goal?.acceptanceRefs || []).includes("AC01"), `acceptanceRefs ${JSON.stringify(body.goal?.acceptanceRefs)}`);
          assert(Array.isArray(body.goal?.sourceRefs) && body.goal.sourceRefs.length > 0, "sourceRefs missing");
          assert(
            !body.approvalPolicy || body.approvalPolicy.makerChecker !== true,
            `custom standard flow unexpectedly sent maker-checker policy: ${JSON.stringify(body.approvalPolicy)}`
          );
          const taskApi = await taskFromApi(page, createdTaskId);
          assert(taskApi.status === 200, `created task API ${taskApi.status}`);
          assert(taskApi.body.goal.instructionRef === requirement, "task instructionRef mismatch");
          assert(taskApi.body.goal.allow.some((clause) => clause.objectRef === "path:web/index.html"), "task allow mismatch");
          assert(taskApi.body.creator === "carol@example.com", `creator ${taskApi.body.creator}`);
          assert(taskApi.body.phase === "QUEUED", `phase ${taskApi.body.phase}`);
          const workspaceTitle = await page.locator(SELECTORS.workspaceTitle).textContent();
          const workspaceRawTitle = await page.locator(SELECTORS.workspaceTitle).getAttribute("data-raw-title");
          assert(workspaceRawTitle === requirement, `workspace raw title ${JSON.stringify(workspaceRawTitle)}`);
          assert(workspaceTitle.length > 0 && workspaceTitle !== workspaceRawTitle, `workspace human title ${JSON.stringify(workspaceTitle)}`);
          // Draft cleared + clientTaskId rotated after success.
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await settle(page, { waitMs: 800 });
          const afterCreate = await page.evaluate(() => ({
            requirement: document.querySelector("#wizardRequirement")?.value || "",
            key: document.querySelector("#wizardClientTaskId")?.value || "",
            step: document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]')?.getAttribute("data-wizard-step"),
          }));
          assert(afterCreate.requirement === "", "draft requirement was not cleared after create");
          assert(afterCreate.step === "1", `returned to step ${afterCreate.step}`);
          assert(afterCreate.key && afterCreate.key !== keyBefore, `clientTaskId not rotated: ${afterCreate.key} vs ${keyBefore}`);
          assert(taskPosts(diag).length === 1, "extra task POST after revisiting create");
          return {
            createdTaskId,
            keyBefore,
            keyAfter: afterCreate.key,
            compileRequests: compilePosts(diag).length,
            taskPosts: posts.length,
            editedCondition,
            workspaceTitle,
          };
        });
      }
    );

    await runCheck(
      "B03",
      "1B scenario pack + dual-approval quorum (zh): pack card prefill → read-only policy (maker-checker, required 2) → N10 → summary → create; no approvalPolicy override, task carries requiredApprovals=2",
      "P0",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "zh", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "zh", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await page.waitForTimeout(500);
          await page.locator(WIZ.scenarioCard("dual-approval")).first().click();
          await page.waitForFunction(
            () => (document.querySelector("#wizardRequirement")?.value || "").trim().length > 0,
            { timeout: 10000 }
          );
          await waitWizardStep1Ready(page);
          await page.waitForTimeout(500);
          const packRequirement = await page.locator(WIZ.requirement).inputValue();
          assert(packRequirement.includes("web/index.html"), `pack requirement ${packRequirement.slice(0, 80)}`);
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step2-pack"), state);
          await page.locator(WIZ.next2).click();
          await waitWizardPanel(page, 3);
          await selectWizardHarness(page, "codex", { nodeId: "N10" });
          await page.waitForTimeout(500);
          const step3 = await page.evaluate(() => ({
            nodes: Array.from(document.querySelectorAll(".ac-node-card[data-node-id]")).map((node) => ({
              id: node.getAttribute("data-node-id"),
              online: node.getAttribute("data-node-online"),
              selected: node.getAttribute("data-node-selected"),
            })),
            policySource: document.querySelector("#wizardPolicyBox")?.getAttribute("data-policy-source"),
            readonlyNote: (document.querySelector('#wizardPolicyBox [data-policy-readonly="true"]') || {}).innerText || "",
            policyText: (document.querySelector("#wizardPolicyBox") || {}).innerText || "",
            makerControl: Boolean(document.querySelector("#wizardMakerChecker")),
            requiredControl: Boolean(document.querySelector("#wizardRequiredApprovals")),
          }));
          const n10 = step3.nodes.find((node) => node.id === "N10");
          assert(n10 && n10.selected === "true" && n10.online === "true", `N10 ${JSON.stringify(n10)}`);
          assert(step3.policySource === "scenario", `policy source ${step3.policySource}`);
          assert(step3.readonlyNote.trim().length > 0, "scenario policy read-only note missing");
          assert(/2/.test(step3.readonlyNote), `policy note missing required 2: ${step3.readonlyNote}`);
          assert(step3.makerControl === false && step3.requiredControl === false, "pack policy must be read-only (no override controls)");
          await page.locator(WIZ.next3).click();
          await waitStep4Ready(page);
          await page.waitForTimeout(500);
          const step4 = await page.evaluate(() => ({
            summary: (document.querySelector("#wizardSummary") || {}).innerText || "",
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
            createDisabled: document.querySelector("#wizardCreateButton")?.disabled,
          }));
          assert(/2/.test(step4.summary), "summary does not show required approvals 2");
          assert(step4.confirm === false && step4.createDisabled === true, "create not gated by confirmation");
          assert(taskPosts(diag).length === 0, "pack task auto-created");
          const keyBefore = await page.locator(WIZ.clientTaskId).inputValue();
          await confirmCreate(page);
          await page.locator(WIZ.createButton).click();
          const createdTaskId = await waitWorkspaceAfterCreate(page);
          const posts = taskPosts(diag);
          assert(posts.length === 1, `task posts ${posts.length}`);
          const body = JSON.parse(posts[0].postData || "{}");
          assert(body.scenarioPackId === "dual-approval", `scenarioPackId ${body.scenarioPackId}`);
          assert(!("approvalPolicy" in body), "scenario flow must not send approvalPolicy override");
          assert(body.goal?.instructionRef === packRequirement, "pack instructionRef mismatch");
          assert(body.goal.allow.some((clause) => clause.objectRef === "path:web/index.html"), "pack allow missing");
          assert(body.goal.deny.some((clause) => clause.objectRef === "path:ac/store.py"), "pack deny missing");
          assert(body.goal.acceptanceRefs.includes("AC01"), "pack acceptance AC01 missing");
          assert(body.clientTaskId === keyBefore, "clientTaskId mismatch");
          const taskApi = await taskFromApi(page, createdTaskId);
          assert(taskApi.status === 200, `task API ${taskApi.status}`);
          assert(taskApi.body.approvalPolicy.requiredApprovals === 2, JSON.stringify(taskApi.body.approvalPolicy));
          assert(taskApi.body.approvalPolicy.makerChecker === true, JSON.stringify(taskApi.body.approvalPolicy));
          assert(taskApi.body.scenarioPack?.id === "dual-approval", JSON.stringify(taskApi.body.scenarioPack));
          assert(taskApi.body.phase === "QUEUED", `phase ${taskApi.body.phase}`);
          return {
            createdTaskId,
            requiredApprovals: taskApi.body.approvalPolicy.requiredApprovals,
            scenarioPack: taskApi.body.scenarioPack.id,
            noApprovalPolicyOverride: true,
          };
        });
      }
    );

    await runCheck(
      "B04",
      "1B compiler failure fallback: 500 from GoalCompiler keeps requirement, shows fallback, allows manual allow clause + node/summary/create without JSON; no block; no auto-create",
      "P1",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await page.route("**/api/v1/goals/compile", (route) =>
            route.fulfill({
              status: 500,
              contentType: "application/json",
              body: JSON.stringify({ code: "INTERNAL", message: "simulated compiler outage" }),
            })
          );
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await page.locator(WIZ.requirement).fill(WIZARD_REQUIREMENTS.en);
          await page.waitForFunction(
            () => /could not produce|500|INTERNAL|fallback/i.test((document.querySelector("#wizardCompileStatus") || {}).innerText || ""),
            { timeout: 15000 }
          );
          await page.waitForTimeout(500);
          const step1 = await page.evaluate(() => ({
            requirement: document.querySelector("#wizardRequirement")?.value || "",
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            nextDisabled: document.querySelector("#wizardNext1")?.disabled,
          }));
          assert(step1.requirement === WIZARD_REQUIREMENTS.en, "requirement lost after compile failure");
          assert(/could not produce|simulated compiler outage|500/i.test(step1.status), `compile failure not shown: ${step1.status}`);
          assert(step1.nextDisabled === false, "fallback blocks continuing to structured editor");
          assert(taskPosts(diag).length === 0, "task auto-created on compile failure");
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2);
          await page.waitForTimeout(600);
          const fallback = await page.evaluate(() => ({
            text: (document.querySelector('[data-wizard-panel="2"]') || {}).innerText || "",
            errors: document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]').length,
            cards: document.querySelectorAll("[data-clause-card]").length,
          }));
          assert(/fallback/i.test(fallback.text), "fallback notice missing in step 2");
          assert(fallback.errors >= 1, "fallback without allow clause should show blocking preflight");
          await page.locator(WIZ.addAllow).click();
          await page.waitForSelector(WIZ.clauseEditor, { timeout: 8000 });
          await page.locator(WIZ.clauseField("objectRef")).fill("path:web/index.html");
          await page.locator(WIZ.clauseField("conditions")).fill("only inside workspace; manual fallback clause");
          await page.locator(WIZ.saveClause).click();
          await page.waitForFunction(
            () => document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]').length === 0,
            { timeout: 8000 }
          );
          await page.locator(WIZ.next2).click();
          await waitWizardPanel(page, 3);
          await selectWizardHarness(page, "codex", { nodeId: "N10" });
          await page.waitForTimeout(400);
          assert((await page.locator(".ac-node-card[data-node-id]").count()) >= 2, "nodes missing in fallback flow");
          await page.locator(WIZ.next3).click();
          await waitStep4Ready(page);
          await page.waitForTimeout(400);
          const summary = await page.locator(WIZ.summary).innerText();
          assert(summary.includes("path:web/index.html"), "manual allow missing from summary");
          assert(summary.includes(WIZARD_REQUIREMENTS.en), "requirement missing from summary");
          await confirmCreate(page);
          await page.locator(WIZ.createButton).click();
          const createdTaskId = await waitWorkspaceAfterCreate(page);
          const posts = taskPosts(diag);
          assert(posts.length === 1, `task posts ${posts.length}`);
          const body = JSON.parse(posts[0].postData || "{}");
          assert(body.goal.instructionRef === WIZARD_REQUIREMENTS.en, "fallback instructionRef lost");
          const allow = (body.goal.allow || []).find((clause) => clause.objectRef === "path:web/index.html");
          assert(allow && allow.conditions?.includes("only inside workspace; manual fallback clause"), "manual allow clause not sent");
          const taskApi = await taskFromApi(page, createdTaskId);
          assert(taskApi.status === 200 && taskApi.body.phase === "QUEUED", `created task ${taskApi.status}`);
          assert(diag.httpErrors.some((entry) => entry.status === 500 && entry.url.includes("/goals/compile")), "expected simulated compile 500 not observed");
          assert(diag.pageErrors.length === 0, `pageErrors ${JSON.stringify(diag.pageErrors)}`);
          await page.unroute("**/api/v1/goals/compile");
          return { createdTaskId, fallbackErrorsBlockedUntilAllow: true, manualAllowSent: true, compile500Observed: true };
        });
      }
    );

    await runCheck(
      "B05",
      "1B advanced JSON unknown fields: warning + preserved in draft/export + blocking preflight (no silent drop); restoring JSON clears the error; advanced drawer collapsed by default",
      "P1",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", scenario: "dual-approval", step: 4, project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          // A fresh step-4 link has no explicit harness. It must stop at execution
          // before any helper selects a harness or advances to review.
          assert(new URL(page.url()).searchParams.get("step") === "3", "unconfirmed link must return to step 3");
          assert(await page.locator(WIZ.panel(3)).isVisible(), "simple mode lost the validated execution step");
          assert(await page.locator("[data-harness-radio]:checked").count() === 0, "harness selected implicitly");
          assert(await page.locator(WIZ.selectedNode).count() === 0, "node selected implicitly");
          await ensureWizardStep4(page);
          await waitStep4Ready(page);
          await page.waitForTimeout(500);
          const collapsed = await page.evaluate(() => Boolean(document.querySelector("#wizardAdvancedJson")?.open));
          assert(collapsed === false, "advanced JSON drawer open by default");
          const collapsedVisible = await page.evaluate(() => {
            const textarea = document.querySelector("#wizardGoalJson");
            return Boolean(textarea && textarea.getBoundingClientRect().height > 0);
          });
          assert(collapsedVisible === false, "advanced JSON textarea visibly rendered while drawer is closed (P1)");
          await openAdvancedJson(page);
          const original = await page.locator(WIZ.goalJson).inputValue();
          const parsed = JSON.parse(original);
          parsed["x-vendor"] = { nested: true };
          await page.locator(WIZ.goalJson).fill(JSON.stringify(parsed, null, 2));
          await page.locator(WIZ.importJson).click();
          await page.waitForFunction(
            () => Boolean(document.querySelector('[data-json-unknown="true"]')),
            { timeout: 8000 }
          );
          await page.waitForTimeout(500);
          const unknown = await page.evaluate(() => ({
            note: (document.querySelector('[data-json-unknown="true"]') || {}).innerText || "",
            notice: (document.querySelector("#wizardJsonNotice") || {}).innerText || "",
            jsonHasField: (document.querySelector("#wizardGoalJson")?.value || "").includes("x-vendor"),
            preflightErrors: Array.from(document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]')).map((node) => node.innerText || ""),
            createDisabled: document.querySelector("#wizardCreateButton")?.disabled,
          }));
          assert(/x-vendor/.test(unknown.note), `unknown-field note missing x-vendor: ${unknown.note}`);
          assert(unknown.jsonHasField === true, "unknown field silently dropped from JSON");
          assert(unknown.preflightErrors.some((text) => /x-vendor/.test(text)), `unknown field not blocking preflight: ${JSON.stringify(unknown.preflightErrors)}`);
          assert(unknown.createDisabled === true, "create enabled with unknown field");
          assert(taskPosts(diag).length === 0, "task created with unknown field");
          const draftState = await page.evaluate(() => {
            const entries = {};
            for (let i = 0; i < localStorage.length; i += 1) {
              const key = localStorage.key(i);
              entries[key] = localStorage.getItem(key);
            }
            const drafts = Object.entries(entries)
              .filter(([key]) => key.startsWith("ac.ui.v1.") && key.endsWith(".draft"))
              .map(([key, raw]) => {
                let parsed = null;
                try {
                  parsed = JSON.parse(raw);
                } catch {
                  parsed = null;
                }
                return { key, raw, parsed };
              });
            return { keys: Object.keys(entries), drafts };
          });
          assert(draftState.drafts.length >= 1, `no ac.ui.v1.*.draft entry after unknown import: ${JSON.stringify(draftState.keys)}`);
          const unknownDraft = draftState.drafts[0];
          assert(unknownDraft.raw.includes("x-vendor"), "unknown field not present in raw localStorage draft");
          assert(
            unknownDraft.parsed?.value?.goal?.["x-vendor"]?.nested === true,
            `unknown field not preserved in parsed draft goal: ${JSON.stringify(unknownDraft.parsed?.value?.goal?.["x-vendor"])}`
          );
          assert(
            unknownDraft.parsed?.value?.requirement?.includes("web/index.html"),
            "draft requirement missing in localStorage payload"
          );
          const storageProblems = storageFindings(await storageAudit(page));
          assert(storageProblems.length === 0, `draft storage findings: ${JSON.stringify(storageProblems)}`);
          await page.locator(WIZ.exportJson).click();
          await page.waitForTimeout(400);
          assert((await page.locator(WIZ.goalJson).inputValue()).includes("x-vendor"), "export dropped unknown field");
          const stillOpen = await page.evaluate(() => Boolean(document.querySelector("#wizardAdvancedJson")?.open));
          if (!stillOpen) await openAdvancedJson(page);
          await page.locator(WIZ.goalJson).fill(original);
          await page.locator(WIZ.importJson).click();
          await page.waitForFunction(
            () => document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]').length === 0,
            { timeout: 8000 }
          );
          await confirmCreate(page);
          assert((await page.locator(WIZ.goalJson).inputValue()).includes("x-vendor") === false, "restored JSON still has unknown field");
          const restoredDraft = await page.evaluate(() => {
            const key = Object.keys(localStorage).find((item) => item.startsWith("ac.ui.v1.") && item.endsWith(".draft"));
            if (!key) return null;
            const raw = localStorage.getItem(key);
            let parsed = null;
            try {
              parsed = JSON.parse(raw);
            } catch {
              parsed = null;
            }
            return { key, raw, goal: parsed?.value?.goal || null };
          });
          assert(restoredDraft && !restoredDraft.raw.includes("x-vendor"), "localStorage draft still contains unknown field after restore");
          assert(
            restoredDraft.goal && !Object.prototype.hasOwnProperty.call(restoredDraft.goal, "x-vendor"),
            `restored draft goal still has x-vendor: ${JSON.stringify(restoredDraft.goal)}`
          );
          assert(decisionPosts(diag).length === 0 && taskPosts(diag).length === 0, "unexpected write while testing unknown fields");
          return {
            unknownPreservedInDraftAndExport: true,
            draftKey: unknownDraft.key,
            draftPreservedUnknownGoalField: unknownDraft.parsed?.value?.goal?.["x-vendor"],
            draftRestoredWithoutUnknown: true,
            blockingPreflightError: unknown.preflightErrors[0]?.slice(0, 160),
            restoredJsonClearsError: true,
            advancedCollapsedByDefault: true,
          };
        });
      }
    );

    await runCheck(
      "B06",
      "1B KEY_REUSED repair: 409 preserves form/draft/key and shows repair; rotate clientTaskId + retry succeeds; created task has dual-approval policy",
      "P1",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await page.route("**/api/v1/tasks", (route) => {
            if (route.request().method() !== "POST") return route.continue();
            return route.fulfill({
              status: 409,
              contentType: "application/json",
              body: JSON.stringify({ code: "KEY_REUSED", message: "idempotency key was reused with a different payload" }),
            });
          });
          await goto(page, { view: "create", scenario: "dual-approval", step: 4, project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await prepareWizardScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step4-summary"), { lang: "en" });
          await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step4-summary"), state);
          const keyBefore = await page.locator(WIZ.clientTaskId).inputValue();
          const summaryBefore = await page.locator(WIZ.summary).innerText();
          await page.locator(WIZ.createButton).click();
          await page.waitForSelector("#wizardCreateError", { timeout: 12000 });
          await page.waitForTimeout(400);
          const errorState = await page.evaluate(() => ({
            code: document.querySelector("#wizardCreateError")?.getAttribute("data-create-error-code"),
            text: (document.querySelector("#wizardCreateError") || {}).innerText || "",
            key: document.querySelector("#wizardClientTaskId")?.value || "",
            hasRepair: Boolean(document.querySelector("#wizardNewClientTaskId")),
            url: location.href,
            summary: (document.querySelector("#wizardSummary") || {}).innerText || "",
          }));
          assert(errorState.code === "KEY_REUSED", `error code ${errorState.code}`);
          assert(/client task id|clientTaskId|already used/i.test(errorState.text), `KEY_REUSED message: ${errorState.text}`);
          assert(errorState.key === keyBefore, "clientTaskId changed on KEY_REUSED");
          assert(errorState.hasRepair === true, "KEY_REUSED repair button missing");
          assert(errorState.summary === summaryBefore, "summary/form changed on KEY_REUSED");
          assert(!errorState.url.includes("task="), "workspace opened despite KEY_REUSED");
          await page.locator("#wizardNewClientTaskId").click();
          await page.waitForFunction(
            (previous) => {
              const input = document.querySelector("#wizardClientTaskId");
              return Boolean(input && input.value && input.value !== previous && !document.querySelector("#wizardCreateError"));
            },
            keyBefore,
            { timeout: 10000 }
          );
          const keyRotated = await page.locator(WIZ.clientTaskId).inputValue();
          await page.unroute("**/api/v1/tasks");
          if (!(await page.locator(WIZ.confirmCreate).isChecked())) await page.locator(WIZ.confirmCreate).check();
          await page.waitForFunction(
            () => {
              const button = document.querySelector("#wizardCreateButton");
              return Boolean(button && !button.disabled);
            },
            { timeout: 10000 }
          );
          await page.locator(WIZ.createButton).click();
          const createdTaskId = await waitWorkspaceAfterCreate(page);
          const posts = taskPosts(diag);
          assert(posts.length === 2, `expected 2 POST /api/v1/tasks (409 + 201), got ${posts.length}`);
          const body = JSON.parse(posts[1].postData || "{}");
          assert(body.clientTaskId === keyRotated, `retry clientTaskId ${body.clientTaskId} vs ${keyRotated}`);
          assert(body.scenarioPackId === "dual-approval", `scenarioPackId ${body.scenarioPackId}`);
          const taskApi = await taskFromApi(page, createdTaskId);
          assert(taskApi.status === 200 && taskApi.body.approvalPolicy.requiredApprovals === 2, "created task after KEY_REUSED repair lacks quorum policy");
          assert(diag.httpErrors.some((entry) => entry.status === 409 && entry.url.includes("/api/v1/tasks")), "expected simulated 409 not observed");
          assert(diag.pageErrors.length === 0, `pageErrors ${JSON.stringify(diag.pageErrors)}`);
          return { keyBefore, keyRotated, createdTaskId, taskPosts: posts.length, keyReusedRepair: true };
        });
      }
    );

    await runCheck(
      "B07",
      "1B IME-safe + keyboard: composition in requirement textarea does not auto-create/advance; Enter inserts newline; compile + Next reachable by keyboard",
      "P1",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.requirement, { timeout: 15000 });
          await page.locator(WIZ.requirement).click();
          let imeSupported = true;
          try {
            const cdp = await page.context().newCDPSession(page);
            await cdp.send("Input.imeSetComposition", {
              text: "只修改 web/index.html",
              selectionStart: 15,
              selectionEnd: 15,
            });
            await page.waitForTimeout(350);
            const during = await page.evaluate(() => ({
              value: document.querySelector("#wizardRequirement")?.value || "",
              step: document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]')?.getAttribute("data-wizard-step"),
              url: location.href,
            }));
            assert(during.step === "1", `step advanced during IME composition: ${during.step}`);
            assert(!during.url.includes("task="), "workspace opened during IME composition");
            await cdp.send("Input.insertText", { text: WIZARD_REQUIREMENTS.en });
            await cdp.send("Input.imeSetComposition", { text: "", selectionStart: 0, selectionEnd: 0 });
            await cdp.detach().catch(() => {});
          } catch (error) {
            imeSupported = false;
            await page.locator(WIZ.requirement).fill(WIZARD_REQUIREMENTS.en);
          }
          await page.waitForTimeout(500);
          assert(taskPosts(diag).length === 0, "task created during IME input");
          const valueAfterComposition = await page.locator(WIZ.requirement).inputValue();
          assert(valueAfterComposition.includes("web/index.html"), `composition text lost: ${valueAfterComposition}`);
          // Enter inside textarea inserts newline; never creates/advances.
          await page.locator(WIZ.requirement).press("End");
          await page.keyboard.press("Enter");
          await page.waitForTimeout(300);
          const afterEnter = await page.evaluate(() => ({
            value: document.querySelector("#wizardRequirement")?.value || "",
            step: document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]')?.getAttribute("data-wizard-step"),
            url: location.href,
          }));
          assert(afterEnter.value.includes("\n"), "Enter did not insert newline in the requirement textarea");
          assert(afterEnter.step === "1" && !afterEnter.url.includes("task="), "Enter in textarea advanced/created");
          assert(taskPosts(diag).length === 0, "task created after Enter in textarea");
          // Keyboard activation of Compile (Enter on focused button) → Next via Enter.
          await waitWizardCompiled(page);
          await page.locator(WIZ.next1).focus();
          await page.keyboard.press("Enter");
          await waitWizardPanel(page, 2, { minClauses: 1 });
          await page.waitForTimeout(400);
          const step2 = await page.evaluate(() => ({
            step: document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]')?.getAttribute("data-wizard-step"),
            cards: document.querySelectorAll("[data-clause-card]").length,
          }));
          assert(step2.step === "2" && step2.cards >= 1, `keyboard Next failed: ${JSON.stringify(step2)}`);
          assert(taskPosts(diag).length === 0, "task auto-created during keyboard flow");
          return {
            imeSupported,
            valueAfterComposition: valueAfterComposition.slice(0, 60),
            newlineInserted: true,
            keyboardNextReachedStep2: true,
            taskPosts: 0,
          };
        });
      }
    );

    await runCheck(
      "B08",
      "1B unresolved questions: conflicting requirement yields question card (q-1) + warnings; answer by editing/recompiling clears questions; no auto-create",
      "P1",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await page.locator(WIZ.requirement).fill(WIZARD_QUESTION_REQUIREMENT);
          await waitWizardCompiled(page);
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await waitForScreen(page, STAGE_1B_SCREENS.find((s) => s.name === "create-step2-questions"), state);
          const withQuestion = await page.evaluate(() => ({
            questions: Array.from(document.querySelectorAll("#wizardQuestions [data-question-id]")).map((node) => ({
              id: node.getAttribute("data-question-id"),
              text: node.innerText || "",
            })),
            warnings: (document.querySelector("#wizardPreflight") || {}).innerText || "",
            cards: document.querySelectorAll("[data-clause-card]").length,
          }));
          assert(withQuestion.questions.length >= 1, "question card missing for conflicting requirement");
          assert(withQuestion.questions.some((q) => q.id === "q-1"), JSON.stringify(withQuestion.questions.map((q) => q.id)));
          assert(/unresolved question|question/i.test(withQuestion.warnings), "question warning missing in preflight");
          assert(taskPosts(diag).length === 0, "task created while question unresolved");
          const compilesBefore = compilePosts(diag).length;
          await page.locator('#wizardQuestions [data-action="wizard-edit-requirement"]').first().click();
          await page.waitForSelector(WIZ.requirement, { state: "visible", timeout: 8000 });
          const clarified = "Update the dashboard in web/index.html and forbid query writeback; verify with AC01.";
          await page.locator(WIZ.requirement).fill(clarified);
          await waitWizardCompiled(page);
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForFunction(
            () => document.querySelectorAll("#wizardQuestions [data-question-id]").length === 0,
            { timeout: 12000 }
          );
          const after = await page.evaluate(() => ({
            questions: document.querySelectorAll("#wizardQuestions [data-question-id]").length,
            cards: document.querySelectorAll("[data-clause-card]").length,
            step: document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]')?.getAttribute("data-wizard-step"),
          }));
          assert(after.questions === 0, `questions persisted after clarification: ${after.questions}`);
          assert(after.step === "2" && after.cards >= 2, JSON.stringify(after));
          assert(compilePosts(diag).length > compilesBefore, "clarification did not recompile");
          assert(taskPosts(diag).length === 0, "task auto-created after clarification");
          return { firstQuestionId: "q-1", questionsAfterClarification: 0, compiles: compilePosts(diag).length };
        });
      }
    );

    await runCheck(
      "B09",
      "1B multiline requirement (newline/tab): compiles without false-empty error, preserves newlines/tabs in summary, create body instructionRef and created task; workspace title uses first line",
      "P1",
      async () => {
        const requirement = "Only modify web/index.html;\n\tdon't modify ac/store.py;\nverify with AC01.";
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await page.locator(WIZ.requirement).fill(requirement);
          await waitWizardCompiled(page);
          await page.waitForTimeout(400);
          const step1 = await page.evaluate(() => ({
            value: document.querySelector("#wizardRequirement")?.value || "",
            tone: document.querySelector("#wizardCompileStatus")?.getAttribute("data-tone"),
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            nextDisabled: document.querySelector("#wizardNext1")?.disabled,
          }));
          assert(step1.value === requirement, "multiline requirement not preserved in textarea");
          assert(step1.tone === "ok" && /Compiled:|已编译：/.test(step1.status), `multiline compile failed: ${JSON.stringify(step1)}`);
          assert(!/Requirement is empty/i.test(step1.status), "multiline requirement reported as empty");
          assert(step1.nextDisabled === false, "Next disabled after multiline compile");
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForTimeout(400);
          const step2 = await page.evaluate(() => ({
            cards: document.querySelectorAll("[data-clause-card]").length,
            preflightErrors: document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]').length,
            requirement: document.querySelector("#wizardRequirement")?.value || "",
          }));
          assert(step2.cards >= 4, `multiline clause cards ${step2.cards}`);
          assert(step2.preflightErrors === 0, `multiline preflight errors ${step2.preflightErrors}`);
          assert(step2.requirement === requirement, "multiline requirement lost on step2");
          await page.locator(WIZ.next2).click();
          await waitWizardPanel(page, 3);
          await selectWizardHarness(page, "codex", { nodeId: "N10" });
          await page.locator(WIZ.next3).click();
          await waitStep4Ready(page);
          const summary = await page.locator(WIZ.summary).innerText();
          assert(summary.includes(requirement), `multiline requirement not preserved in summary: ${JSON.stringify(summary.slice(0, 300))}`);
          await confirmCreate(page);
          await page.locator(WIZ.createButton).click();
          const createdTaskId = await waitWorkspaceAfterCreate(page);
          const posts = taskPosts(diag);
          assert(posts.length === 1, `multiline task posts ${posts.length}`);
          const body = JSON.parse(posts[0].postData || "{}");
          assert(body.goal?.instructionRef === requirement, `multiline instructionRef mismatch: ${JSON.stringify(body.goal?.instructionRef)}`);
          assert(body.goal.allow.some((clause) => clause.objectRef === "path:web/index.html"), "multiline allow missing");
          assert(body.goal.deny.some((clause) => clause.objectRef === "path:ac/store.py"), "multiline deny missing");
          const taskApi = await taskFromApi(page, createdTaskId);
          assert(taskApi.status === 200, `multiline task API ${taskApi.status}`);
          assert(taskApi.body.goal.instructionRef === requirement, "multiline task instructionRef mismatch");
          const workspaceTitle = await page.locator(SELECTORS.workspaceTitle).textContent();
          const workspaceRawTitle = await page.locator(SELECTORS.workspaceTitle).getAttribute("data-raw-title");
          assert(workspaceRawTitle === "Only modify web/index.html;", `multiline workspace raw title ${JSON.stringify(workspaceRawTitle)}`);
          assert(workspaceTitle.length > 0 && workspaceTitle !== workspaceRawTitle, `multiline workspace human title ${JSON.stringify(workspaceTitle)}`);
          assert(diag.pageErrors.length === 0, `multiline pageErrors ${JSON.stringify(diag.pageErrors)}`);
          return {
            createdTaskId,
            requirementLength: requirement.length,
            newlineCount: requirement.split("\n").length - 1,
            summaryPreserved: true,
            instructionRefPreserved: true,
            workspaceTitle,
          };
        });
      }
    );

    await runCheck(
      "B10",
      "1B restored-draft honesty: reload shows 'Restored draft — unverified' + RECOMPILE_REQUIRED and blocks Create until recompile; fresh recompile restores q-1; fallback draft never claims compiled; recovery create works",
      "P1",
      async () => {
        // 1) Pack step-4 draft restored: Create blocked until an explicit recompile, then full recovery.
        const packRestore = await withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", scenario: "dual-approval", step: 4, project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await ensureWizardStep4(page);
          await waitStep4Ready(page);
          await page.waitForTimeout(900);
          const requirementBefore = await page.locator(WIZ.requirement).inputValue();
          await page.reload({ waitUntil: "domcontentloaded" });
          await showAdvancedWizard(page);
          await page.waitForFunction(
            () => {
              const panel = document.querySelector('[data-wizard-panel="4"]');
              const status = document.querySelector("#wizardCompileStatus");
              return Boolean(
                panel &&
                  !panel.hidden &&
                  status &&
                  /Restored draft — unverified|已恢复草稿——尚未验证/.test(status.innerText || "")
              );
            },
            { timeout: 20000 }
          );
          await page.waitForFunction(
            () => /N10/.test((document.querySelector("#wizardSummary") || {}).innerText || ""),
            { timeout: 15000 }
          );
          await settle(page, { waitMs: 500 });
          const restored = await page.evaluate(() => ({
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            tone: document.querySelector("#wizardCompileStatus")?.getAttribute("data-tone"),
            draftNotice: document.querySelector("#consoleWizard")?.innerText || "",
            preflightErrors: Array.from(
              document.querySelectorAll('[data-wizard-panel]:not([hidden]) [data-preflight-item="error"]')
            ).map((node) => node.innerText || ""),
            createDisabled: document.querySelector("#wizardCreateButton")?.disabled,
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
            requirement: document.querySelector("#wizardRequirement")?.value || "",
          }));
          assert(/Restored draft — unverified/i.test(restored.status), `restored status: ${restored.status}`);
          assert(restored.tone === "warning", `restored status tone ${restored.tone}`);
          assert(
            restored.preflightErrors.some((text) => /Restored draft has not been verified|Recompile to refresh/i.test(text)),
            `restored preflight errors: ${JSON.stringify(restored.preflightErrors)}`
          );
          assert(restored.createDisabled === true, "Create enabled for unverified restored draft");
          assert(restored.confirm === false, "confirm should reset after reload");
          assert(restored.requirement === requirementBefore, "restored requirement mismatch");
          assert(!/Compiled:\s*0 clauses/i.test(restored.status), "restored draft claimed compiled 0 clauses");
          await page.locator(WIZ.confirmCreate).check();
          await page.waitForTimeout(350);
          assert((await page.locator(WIZ.createButton).isDisabled()) === true, "confirm alone enabled Create on unverified restored draft");
          // Fix (Confirm) link returns to step 2; recompile there with the real compiler.
          await page
            .locator('[data-wizard-panel]:not([hidden]) [data-action="wizard-fix"][data-target="recompile"]')
            .first()
            .click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForTimeout(500);
          await page.locator('[data-wizard-panel]:not([hidden]) #wizardRecompileButton').click();
          await page.waitForFunction(
            () => {
              const status = document.querySelector("#wizardCompileStatus");
              return Boolean(status && /Compiled:|已编译：/.test(status.innerText || "") && status.getAttribute("data-tone") === "ok");
            },
            { timeout: 15000 }
          );
          await page.waitForFunction(
            () =>
              document.querySelectorAll(
                '[data-wizard-panel]:not([hidden]) [data-preflight-item="error"]'
              ).length === 0,
            { timeout: 10000 }
          );
          await settle(page, { waitMs: 400 });
          const recompiled = await page.evaluate(() => ({
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            preflightErrors: document.querySelectorAll(
              '[data-wizard-panel]:not([hidden]) [data-preflight-item="error"]'
            ).length,
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
          }));
          assert(recompiled.preflightErrors === 0, `recompiled preflight errors ${recompiled.preflightErrors}`);
          assert(recompiled.confirm === false, "recompile must reset explicit confirmation");
          await page.locator(WIZ.next2).click();
          await waitWizardPanel(page, 3);
          await selectWizardHarness(page, "codex", { nodeId: "N10" });
          await page.locator(WIZ.next3).click();
          await waitStep4Ready(page);
          await page.waitForTimeout(400);
          await confirmCreate(page);
          await page.locator(WIZ.createButton).click();
          const createdTaskId = await waitWorkspaceAfterCreate(page);
          const posts = taskPosts(diag);
          assert(posts.length === 1, `restored recovery task posts ${posts.length}`);
          const body = JSON.parse(posts[0].postData || "{}");
          assert(body.goal?.instructionRef === requirementBefore, "restored recovery instructionRef mismatch");
          assert(body.scenarioPackId === "dual-approval", `restored recovery scenarioPackId ${body.scenarioPackId}`);
          return { createdTaskId, recompiledStatus: recompiled.status, requirementPreserved: true };
        });

        // 2) Unresolved-question draft restored: questions are not persisted; RECOMPILE_REQUIRED blocks;
        //    recompile surfaces q-1 again; clarifying + recompiling clears it.
        const questionRestore = await withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.locator(WIZ.requirement).fill(WIZARD_QUESTION_REQUIREMENT);
          await waitWizardCompiled(page);
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForFunction(
            () => document.querySelectorAll("#wizardQuestions [data-question-id]").length >= 1,
            { timeout: 12000 }
          );
          await page.waitForTimeout(900);
          await page.reload({ waitUntil: "domcontentloaded" });
          await showAdvancedWizard(page);
          await page.waitForFunction(
            () => {
              const panel = document.querySelector('[data-wizard-panel="2"]');
              const status = document.querySelector("#wizardCompileStatus");
              return Boolean(
                panel &&
                  !panel.hidden &&
                  status &&
                  /Restored draft — unverified|已恢复草稿——尚未验证/.test(status.innerText || "")
              );
            },
            { timeout: 20000 }
          );
          await settle(page, { waitMs: 500 });
          const restored = await page.evaluate(() => ({
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            questions: document.querySelectorAll("#wizardQuestions [data-question-id]").length,
            preflightErrors: Array.from(
              document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]')
            ).map((node) => node.innerText || ""),
            requirement: document.querySelector("#wizardRequirement")?.value || "",
          }));
          assert(/Restored draft — unverified/i.test(restored.status), `question restored status: ${restored.status}`);
          assert(restored.questions === 0, `restored draft should not claim persisted questions: ${restored.questions}`);
          assert(
            restored.preflightErrors.some((text) => /Restored draft has not been verified|Recompile to refresh/i.test(text)),
            `question restored preflight errors: ${JSON.stringify(restored.preflightErrors)}`
          );
          assert(restored.requirement === WIZARD_QUESTION_REQUIREMENT, "question restored requirement mismatch");
          // Next2 must be blocked by RECOMPILE_REQUIRED and move focus to preflight.
          await page.locator(WIZ.next2).click();
          await page.waitForTimeout(600);
          const blocked = await page.evaluate(() => ({
            step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
            focused: document.activeElement?.id || "",
            stepError: (document.querySelector("[data-step-error]") || {}).innerText || "",
          }));
          assert(blocked.step === "2" && blocked.focused === "wizardPreflight", `restored question Next2 not blocked/focused: ${JSON.stringify(blocked)}`);
          assert(/blocking issue|Recompile|recompile/i.test(blocked.stepError), `restored blocked stepError: ${blocked.stepError}`);
          // Recompile with the real compiler: q-1 must be surfaced again (fresh evidence).
          await page.locator('[data-wizard-panel]:not([hidden]) #wizardRecompileButton').click();
          await page.waitForFunction(
            () => {
              const status = document.querySelector("#wizardCompileStatus");
              return Boolean(status && /Compiled:|已编译：/.test(status.innerText || "") && status.getAttribute("data-tone") === "ok");
            },
            { timeout: 15000 }
          );
          await page.waitForFunction(
            () => document.querySelectorAll("#wizardQuestions [data-question-id]").length >= 1,
            { timeout: 12000 }
          );
          const afterRecompile = await page.evaluate(() => ({
            questions: Array.from(document.querySelectorAll("#wizardQuestions [data-question-id]")).map((node) => node.getAttribute("data-question-id")),
            preflightErrors: Array.from(
              document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]')
            ).map((node) => node.innerText || ""),
          }));
          assert(afterRecompile.questions.includes("q-1"), `q-1 not restored by recompile: ${JSON.stringify(afterRecompile.questions)}`);
          assert(
            !afterRecompile.preflightErrors.some((text) => /Restored draft has not been verified/i.test(text)),
            `RECOMPILE_REQUIRED persisted after recompile: ${JSON.stringify(afterRecompile.preflightErrors)}`
          );
          await page.locator('#wizardQuestions [data-action="wizard-edit-requirement"]').first().click();
          await page.waitForSelector(WIZ.requirement, { state: "visible", timeout: 8000 });
          await page.locator(WIZ.requirement).fill(
            "Update the dashboard in web/index.html and forbid query writeback; verify with AC01."
          );
          await waitWizardCompiled(page);
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForFunction(
            () => document.querySelectorAll("#wizardQuestions [data-question-id]").length === 0,
            { timeout: 12000 }
          );
          assert(taskPosts(diag).length === 0, "restored-draft question flow auto-created a task");
          return { initialQuestionsAfterRestore: 0, q1AfterRecompile: true, questionsAfterClarify: 0 };
        });

        // 3) Fallback draft restored: honest fallback/unverified state, never "Compiled: 0 clauses".
        const fallbackRestore = await withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await page.route("**/api/v1/goals/compile", (route) =>
            route.fulfill({
              status: 503,
              contentType: "application/json",
              body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated compiler outage" }),
            })
          );
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.locator(WIZ.requirement).fill(WIZARD_REQUIREMENTS.en);
          await page.waitForFunction(
            () => /could not produce|503|UNAVAILABLE|fallback/i.test((document.querySelector("#wizardCompileStatus") || {}).innerText || ""),
            { timeout: 15000 }
          );
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2);
          await page.waitForTimeout(600);
          await page.reload({ waitUntil: "domcontentloaded" });
          await showAdvancedWizard(page);
          await page.waitForFunction(
            () => {
              const panel = document.querySelector('[data-wizard-panel="2"]');
              const status = document.querySelector("#wizardCompileStatus");
              return Boolean(
                panel &&
                  !panel.hidden &&
                  status &&
                  /Restored draft — unverified|已恢复草稿——尚未验证/.test(status.innerText || "")
              );
            },
            { timeout: 20000 }
          );
          await settle(page, { waitMs: 500 });
          const restored = await page.evaluate(() => ({
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            fallbackText: (document.querySelector('[data-wizard-panel="2"]') || {}).innerText || "",
            requirement: document.querySelector("#wizardRequirement")?.value || "",
            preflightErrors: Array.from(
              document.querySelectorAll('#wizardPreflight [data-preflight-item="error"]')
            ).map((node) => node.innerText || ""),
          }));
          assert(/Restored draft — unverified/i.test(restored.status), `fallback restored status: ${restored.status}`);
          assert(!/Compiled:\s*0 clauses/i.test(restored.status), `fallback restored claimed compiled 0 clauses: ${restored.status}`);
          assert(restored.requirement === WIZARD_REQUIREMENTS.en, "fallback restored requirement lost");
          assert(/fallback/i.test(restored.fallbackText), "fallback restored state lost fallback notice");
          assert(
            restored.preflightErrors.some((text) => /Restored draft has not been verified|Recompile to refresh/i.test(text)),
            `fallback restored preflight errors: ${JSON.stringify(restored.preflightErrors)}`
          );
          // Recompile still fails: fallback remains honest; no compiled claim and no task.
          await page.locator('[data-wizard-panel]:not([hidden]) #wizardRecompileButton').click();
          await page.waitForTimeout(1600);
          const afterRecompile = await page.evaluate(() => ({
            status: (document.querySelector("#wizardCompileStatus") || {}).innerText || "",
            fallbackText: (document.querySelector('[data-wizard-panel="2"]') || {}).innerText || "",
            requirement: document.querySelector("#wizardRequirement")?.value || "",
          }));
          assert(!/Compiled:\s*0 clauses/i.test(afterRecompile.status), `fallback recompile claimed compiled 0 clauses: ${afterRecompile.status}`);
          assert(/fallback/i.test(afterRecompile.fallbackText), "fallback state lost after failed recompile");
          assert(afterRecompile.requirement === WIZARD_REQUIREMENTS.en, "fallback requirement lost after failed recompile");
          assert(taskPosts(diag).length === 0, "fallback restored draft auto-created a task");
          assert(diag.pageErrors.length === 0, `fallback restored pageErrors: ${JSON.stringify(diag.pageErrors)}`);
          return { restoredStatus: restored.status, fallbackRecompileHonest: true };
        });

        return { packRestore, questionRestore, fallbackRestore };
      }
    );

    await runCheck(
      "B11",
      "1B wizard focus: empty stepper-2 focuses requirement + step error; Next/Back/stepper focus visible panels; blocked preflight focuses #wizardPreflight; no hidden-button focus",
      "P1",
      async () => {
        const normal = await withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          const active = () =>
            page.evaluate(() => {
              const el = document.activeElement;
              return {
                id: el?.id || "",
                tag: el?.tagName || "",
                panel: el?.getAttribute?.("data-wizard-panel") || "",
                hiddenAncestor: Boolean(el?.closest?.("[hidden]")),
                visible: Boolean(el && el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0),
                step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
                stepError: (document.querySelector("[data-step-error]") || {}).innerText || "",
              };
            });
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.waitForSelector(WIZ.panel(1), { timeout: 15000 });
          await page.waitForTimeout(500);
          await page.locator(WIZ.step(2)).click();
          await page.waitForTimeout(500);
          const emptyStep = await active();
          assert(emptyStep.step === "1" && emptyStep.id === "wizardRequirement", `empty stepper-2 focus: ${JSON.stringify(emptyStep)}`);
          assert(/Requirement is empty|blocking/i.test(emptyStep.stepError), `empty stepper-2 step error: ${emptyStep.stepError}`);
          await page.locator(WIZ.requirement).fill(WIZARD_REQUIREMENTS.en);
          await waitWizardCompiled(page);
          await page.locator(WIZ.next1).focus();
          await page.keyboard.press("Enter");
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForTimeout(450);
          const afterNext = await active();
          assert(afterNext.step === "2" && afterNext.id === "wizardPanel2" && afterNext.panel === "2", `focus after Next1: ${JSON.stringify(afterNext)}`);
          assert(!afterNext.hiddenAncestor && afterNext.visible, "focus after Next1 landed on hidden/invisible element");
          await page.locator(WIZ.back2).click();
          await waitWizardPanel(page, 1);
          await page.waitForTimeout(450);
          const afterBack = await active();
          assert(afterBack.step === "1" && afterBack.id === "wizardPanel1" && afterBack.panel === "1", `focus after Back2: ${JSON.stringify(afterBack)}`);
          assert(!afterBack.hiddenAncestor && afterBack.visible, "focus after Back2 hidden/invisible");
          assert((await page.locator(WIZ.requirement).inputValue()) === WIZARD_REQUIREMENTS.en, "Back2 lost requirement");
          await page.locator(WIZ.step(2)).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForTimeout(450);
          const afterStepper2 = await active();
          assert(afterStepper2.step === "2" && afterStepper2.id === "wizardPanel2", `focus after stepper2: ${JSON.stringify(afterStepper2)}`);
          await page.locator(WIZ.next2).click();
          await waitWizardPanel(page, 3);
          await page.waitForTimeout(500);
          const afterNext2 = await active();
          assert(afterNext2.step === "3" && afterNext2.id === "wizardPanel3" && afterNext2.panel === "3", `focus after Next2: ${JSON.stringify(afterNext2)}`);
          assert(!afterNext2.hiddenAncestor && afterNext2.visible, "focus after Next2 hidden/invisible");
          await page.locator(WIZ.back3).click();
          await waitWizardPanel(page, 2, { minClauses: 2 });
          await page.waitForTimeout(450);
          const afterBack3 = await active();
          assert(afterBack3.id === "wizardPanel2" && afterBack3.panel === "2", `focus after Back3: ${JSON.stringify(afterBack3)}`);
          assert(taskPosts(diag).length === 0, "focus check created a task");
          return { afterNext, afterBack, afterStepper2, afterNext2, afterBack3 };
        });
        const blocked = await withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          await page.route("**/api/v1/goals/compile", (route) =>
            route.fulfill({
              status: 503,
              contentType: "application/json",
              body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated compiler outage" }),
            })
          );
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          await showAdvancedWizard(page);
          await page.locator(WIZ.requirement).fill(WIZARD_REQUIREMENTS.en);
          await page.waitForFunction(
            () => /could not produce|503|UNAVAILABLE|fallback/i.test((document.querySelector("#wizardCompileStatus") || {}).innerText || ""),
            { timeout: 15000 }
          );
          await page.locator(WIZ.next1).click();
          await waitWizardPanel(page, 2);
          await page.waitForTimeout(600);
          await page.locator(WIZ.next2).click();
          await page.waitForTimeout(700);
          const info = await page.evaluate(() => ({
            step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
            focused: document.activeElement?.id || "",
            tag: document.activeElement?.tagName || "",
            stepError: (document.querySelector("[data-step-error]") || {}).innerText || "",
            preflightText: (document.querySelector("#wizardPreflight") || {}).innerText || "",
            preflightVisible: Boolean(document.querySelector("#wizardPreflight")?.getBoundingClientRect().height),
          }));
          assert(info.step === "2" && info.focused === "wizardPreflight", `blocked preflight focus: ${JSON.stringify(info)}`);
          assert(info.preflightVisible && /blocking issue|must be fixed/i.test(info.preflightText), `preflight not visible/blocking: ${JSON.stringify(info)}`);
          assert(info.stepError.length > 0, "blocked preflight step error missing");
          assert(taskPosts(diag).length === 0, "blocked preflight created a task");
          return { focused: info.focused, step: info.step, stepError: info.stepError.slice(0, 120) };
        });
        return { normal, blocked };
      }
    );

    await runCheck(
      "B15",
      "1B node discovery fails safely and recovers; direct steps 3/4 load nodes; node fetch failure shows retry (not stuck loading), retry recovers N10/ready, then confirm gates Create",
      "P2",
      async () => {
        return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page, diag) => {
          let failNodes = true;
          await page.route("**/api/v1/projects/P9/nodes**", (route) =>
            failNodes
              ? route.fulfill({
                  status: 500,
                  contentType: "application/json",
                  body: JSON.stringify({ code: "INTERNAL", message: "nodes down" }),
                })
              : route.continue()
          );
          await goto(page, { view: "create", project: "P9", lang: "en", theme: "light" });
          // Capability discovery uses the same endpoint before the simple
          // wizard opens. Exercise its own failure and explicit retry first.
          const nodeStatuses = (filtered) => diag.responses.filter(({ url }) => {
            const { pathname, searchParams } = new URL(url);
            return pathname === "/api/v1/projects/P9/nodes" && searchParams.has("harness") === filtered;
          }).map(({ status }) => status);
          const alert = page.locator('#wizardAcceptanceResult [role="alert"]');
          await alert.waitFor({ state: "visible" });
          assert(nodeStatuses(false).includes(500), "initial capability discovery did not fail");
          assert((await alert.innerText()).trim(), "missing discovery error message");
          assert(await page.locator("#wizardAcceptancePreview").isDisabled(), "preview enabled without node data");
          assert(await page.locator("#wizardAcceptanceCreate").count() === 0, "Create available without node data");
          failNodes = false;
          await page.locator('[data-action="wizard-acceptance-nodes"]').click();
          await showAdvancedWizard(page);
          assert(nodeStatuses(false).includes(200), "capability discovery retry did not reach the fixture");
          assert(!diag.requests.some((r) => r.method === "POST"), "discovery or retry issued a POST");
          failNodes = true;
          await page.locator(WIZ.requirement).fill("Only modify web/index.html; do not modify ac/store.py; verify with AC01.");
          await waitWizardCompiled(page);
          // Explicit harness selection (task-169): the stepper jump to 3 loads
          // nodes only after a harness is chosen; choose Codex while nodes fail.
          await page.locator(WIZ.step(3)).click();
          await page.waitForFunction(
            () => {
              const panel = document.querySelector('[data-wizard-panel="3"]');
              return Boolean(panel && !panel.hidden && panel.getClientRects().length > 0);
            },
            null,
            { timeout: 12000 }
          );
          await page.locator('[data-harness-option="codex"]').click();
          await page.waitForFunction(
            () => Boolean(document.querySelector('[data-wizard-panel]:not([hidden]) [data-action="wizard-retry-nodes"]')),
            null,
            { timeout: 15000 }
          );
          await page.locator(WIZ.step(4)).click();
          await page.waitForFunction(
            () =>
              document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step") === "4" &&
              Boolean(document.querySelector('[data-wizard-panel]:not([hidden]) [data-action="wizard-retry-nodes"]')),
            { timeout: 15000 }
          );
          await page.waitForTimeout(550);
          const failed = await page.evaluate(() => ({
            step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
            focused: document.activeElement?.id || "",
            summary: (document.querySelector("#wizardSummary") || {}).innerText || "",
            nodePanel: (document.querySelector('[data-wizard-panel="4"]') || {}).innerText || "",
            retryVisible: Boolean(document.querySelector('[data-wizard-panel]:not([hidden]) [data-action="wizard-retry-nodes"]')),
            ready: document.querySelector("#wizardSummary [data-node-summary]")?.getAttribute("data-node-summary") || "",
            createDisabled: document.querySelector("#wizardCreateButton")?.disabled,
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
          }));
          assert(nodeStatuses(true).includes(500), "filtered node lookup did not fail");
          assert(failed.step === "4", `direct stepper-4 step ${failed.step}`);
          assert(failed.retryVisible === true, "node failure left no visible retry (stuck loading)");
          assert(failed.ready !== "ready", `node failure incorrectly reported ready=${failed.ready}`);
          assert(failed.createDisabled === true && failed.confirm === false, "Create enabled while nodes failed");
          assert(!/N10/.test(failed.summary), "node failure still named N10/success");
          assert(/Could not load nodes|retry/i.test(failed.nodePanel), "node failure reason missing in step 4");
          assert(taskPosts(diag).length === 0, "failed node load created a task");
          failNodes = false;
          await page.locator('[data-wizard-panel]:not([hidden]) [data-action="wizard-retry-nodes"]').click();
          await page.waitForFunction(
            () => {
              const summary = document.querySelector("#wizardSummary");
              return Boolean(
                summary &&
                  /N10/.test(summary.innerText || "") &&
                  summary.querySelector('[data-node-summary="ready"]')
              );
            },
            { timeout: 15000 }
          );
          await page.waitForTimeout(500);
          const recovered = await page.evaluate(() => ({
            step: document.querySelector("#consoleWizard [data-wizard-step][aria-current='step']")?.getAttribute("data-wizard-step"),
            ready: document.querySelector("#wizardSummary [data-node-summary]")?.getAttribute("data-node-summary") || "",
            summaryHasN10: /N10/.test((document.querySelector("#wizardSummary") || {}).innerText || ""),
            retryVisible: Boolean(document.querySelector('[data-wizard-panel]:not([hidden]) [data-action="wizard-retry-nodes"]')),
            createDisabled: document.querySelector("#wizardCreateButton")?.disabled,
            confirm: document.querySelector("#wizardConfirmCreate")?.checked === true,
          }));
          assert(nodeStatuses(true).includes(200), "filtered retry did not reach the fixture");
          assert(recovered.step === "4" && recovered.ready === "ready" && recovered.summaryHasN10, `node retry did not recover: ${JSON.stringify(recovered)}`);
          assert(recovered.retryVisible === false, "node retry control still visible after recovery");
          assert(recovered.createDisabled === true && recovered.confirm === false, "Create not gated after node recovery");
          await confirmCreate(page);
          await page.waitForTimeout(300);
          assert((await page.locator(WIZ.createButton).isDisabled()) === false, "Create still disabled after confirm + ready nodes");
          assert(taskPosts(diag).length === 0, "task created before explicit Create click");
          return { unfiltered: nodeStatuses(false), filtered: nodeStatuses(true), failedStepState: { step: failed.step, retryVisible: failed.retryVisible }, recovered };
        });
      }
    );

    await runCreateErrorRetentionCheck({
      id: "B12",
      name: "1B create 400 INVALID_REQUEST: actionable error/focus, form+summary+key+Goal JSON+localStorage draft+confirm preserved, no workspace; retry with same key creates task",
      mode: "400",
      status: 400,
      expectedCode: "INVALID_REQUEST",
      errorPattern: /server rejected|INVALID_REQUEST|400/i,
      expectedHttpStatus: 400,
    });
    await runCreateErrorRetentionCheck({
      id: "B13",
      name: "1B create 403 FORBIDDEN: actionable error/focus, draft+key+Goal JSON+confirm preserved (no key rotation needed), no workspace; retry with same key creates task",
      mode: "403",
      status: 403,
      expectedCode: "FORBIDDEN",
      errorPattern: /forbidden|FORBIDDEN|403/i,
      expectedHttpStatus: 403,
    });
    await runCreateErrorRetentionCheck({
      id: "B14",
      name: "1B create network failure: actionable NETWORK error/focus, draft+key+Goal JSON+confirm preserved, no workspace; retry after network returns creates task",
      mode: "network",
      expectedCode: "NETWORK",
      errorPattern: /network|NETWORK|failed to fetch/i,
    });
  } else {
    rec.skip(
      "B01",
      "Stage 1B not requested (--stage 1a)",
      { wizardProbe }
    );
  }

  /* ---------------------------------------------------------------------
   * G. Aggregate no-auto-decision + read-only assertion
   * ------------------------------------------------------------------- */
  await runCheck(
    "N01",
    "No auto-decision across the entire browser run: zero POST /approvals/*/decisions; pending approvals still pending; no write requests in read-only views/workspace open",
    "P0",
    async () => {
      const allDecisionPosts = trackedDiags.flatMap((entry) => decisionPosts(entry.diag));
      assert(allDecisionPosts.length === 0, `decision POSTs observed: ${JSON.stringify(allDecisionPosts)}`);
      return withPage("carol", { viewport: viewportFor("1440x900"), lang: "en", theme: "light" }, async (page) => {
        await goto(page, { view: "needs", project: "P9", lang: "en", theme: "light" });
        await waitForScreen(page, STAGE_1A_SCREENS.find((s) => s.name === "needs"), state);
        const states = {};
        for (const key of ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial"]) {
          const target = state.tasks[key];
          const detail = await approvalFromApi(page, target.approvalId);
          states[key] = { state: detail.body.state, decisions: detail.body.decisionCount, remaining: detail.body.approvalsRemaining };
          assert(detail.body.state === "PENDING", `${key} state ${detail.body.state}`);
        }
        assert(states.pendingQuorumPartial.decisions === 1, JSON.stringify(states));
        assert(states.pendingQuorumZero.decisions === 0, JSON.stringify(states));
        assert(states.pendingMaker.decisions === 0, JSON.stringify(states));
        const overview = (await overviewFromApi(page, "P9")).body;
        assert(overview.approvals.decisions.recorded === 4, `recorded=${overview.approvals.decisions.recorded}`);
        assert(overview.approvals.decisions.total === 2, `decisions.total=${overview.approvals.decisions.total}`);
        return { decisionPosts: 0, pendingStates: states, recorded: overview.approvals.decisions.recorded };
      });
    }
  );

  /* ---------------------------------------------------------------------
   * H. Collect + write checks.json
   * ------------------------------------------------------------------- */
  const summary = rec.summary();
  const severity = { P0: [], P1: [], P2: [] };
  for (const failure of failedChecks) {
    (severity[failure.priority] || severity.P2).push(failure);
  }
  resultsPayload = {
    schemaVersion: "1",
    stage: wizardAvailable ? "1A+1B" : "1A",
    kind: "ui-stage1-browser-checks",
    generatedAt: new Date().toISOString(),
    tool: "quality/ui/run_checks.mjs",
    base: baseline.base,
    candidate: baseline.candidate,
    testBaseline: loadTestBaseline(),
    environment,
    browserVersion,
    fixture: {
      fixedNow: state.fixedNow,
      populatedProject: state.populatedProject,
      emptyProject: state.emptyProject,
      actors: Object.fromEntries(
        Object.entries(state.actors).map(([name, actor]) => [name, { subject: actor.subject, projects: actor.projects, roles: actor.roles }])
      ),
      tasks: state.tasks,
      reusedExternalFixture: fixture.reused,
      seedMethod: "real coordinator HTTP API + node protocol + signed GitHub webhook intake; no direct DB inserts",
      serverMode: "real concurrent ThreadingHTTPServer; no app.handle serialization",
      commands: ["python3 quality/ui/run_fixture.py --check", "node quality/ui/run_checks.mjs"],
    },
    summary,
    defects: severity,
    failedChecks: failedChecks.map((item) => ({ ...item })),
    checks: rec.checks,
    axe: {
      ran: !SKIP_AXE,
      runs: axeResults,
      totals: axeResults.reduce(
        (acc, item) => {
          for (const key of ["critical", "serious", "moderate", "minor"]) {
            acc[key] += item.counts[key] || 0;
          }
          return acc;
        },
        { critical: 0, serious: 0, moderate: 0, minor: 0 }
      ),
    },
    layout: { ran: !SKIP_LAYOUT, views: layoutResults },
    keyboard: {
      recorded: rec.checks
        .filter((check) => check.id.startsWith("K"))
        .map((check) => ({ id: check.id, name: check.name, status: check.status, details: check.details })),
    },
    stage1b: {
      status: wizardAvailable ? "checked" : "not-requested",
      wizardProbe,
    },
    unverified: [
      ...(wizardAvailable
        ? [
            "Stage 1B browser checks cover: custom English requirement flow, zh dual-approval pack flow (including pack recompile), compiler-failure fallback, unknown top-level Goal field (draft/localStorage/export/preflight/restore), KEY_REUSED repair, real 400 INVALID_REQUEST / 403 FORBIDDEN / network retention, unresolved q-1 question edit+recompile, multiline requirement create, restored-draft honesty/recompile (pack, question, fallback), wizard focus, stepper node-failure retry and IME/keyboard. Other compiler question/conflict/warning variants, unknown clause fields, malformed JSON, other server error codes, scenario packs other than dual-approval, dev-mode in-page actor switch, and full approval-decision/P3/P4/P6 actions are covered by clients/web or coordinator tests, or deferred.",
          ]
        : ["Stage 1B not requested (--stage 1a)."]),
      "Real IdP/Caddy/OIDC chain is covered by deploy smokes; this harness runs the real web client in trusted-header mode behind Playwright-injected trusted headers (loopback only).",
      "This run uses the configured Chromium browser. Other browsers are unverified.",
      "Service workers are blocked during capture/checks to avoid cached-shell nondeterminism; PWA offline/SW behavior is covered by clients/web tests, not this harness.",
      "No real node-runner or model turn runs; task phases/approvals come from real coordinator API + node-protocol simulation + E2 evidence bundles.",
      "No manual screen-reader/AT or zoom/reflow audit; axe-core automated rules only (WCAG 2 A/AA + best-practice tags; 0 critical/serious gate).",
      "Keycloak/OIDC role-group behavior and direct-header precedence are verified by deploy smokes/coordinator/web tests, not this fixture (roles supplied as trusted header).",
      "No visual-diff baseline: screenshots are the Stage 1 baseline; pixel diffs against a previous console do not exist.",
      "Error/offline screenshots cover a malformed deep link and an offline stale-data banner after simulated 503 refresh (expected 503s whitelisted in capture manifest); general PWA/service-worker offline behavior is web-tested with SW blocked here.",
      "Dev-mode in-page actor switch (#consoleActor) is not available in the trusted-header fixture; project switch + trusted-header actor switch via reload are browser-tested (A15/A16); dev-mode actor select is covered by web tests.",
      ...(wizardAvailable
        ? []
        : ["Stage 1B wizard layout and axe checks omitted by --stage 1a."]),
    ],
    cleanup: {
      fixtureTempDirRemoved: !fixture.reused,
      browserClosed: true,
      note: "Browser contexts closed; fixture stopped in finally; temp dirs/logs removed unless --keep.",
    },
  };
} catch (error) {
  fatalError = error;
  console.error("FATAL:", error && error.stack ? error.stack : error);
  rec.fail("FATAL", "Harness fatal error", { error: String(error && error.message ? error.message : error) });
  failedChecks.push({ id: "FATAL", name: "Harness fatal error", priority: "P0", error: String(error) });
} finally {
  try {
    await browser.close();
  } catch {
    // best-effort
  }
  try {
    await fixture.stop();
  } catch {
    // best-effort
  }
  const summary = rec.summary();
  if (!resultsPayload) {
    resultsPayload = {
      schemaVersion: "1",
      stage: "1A",
      kind: "ui-stage1-browser-checks",
      generatedAt: new Date().toISOString(),
      tool: "quality/ui/run_checks.mjs",
      base: baseline.base,
      candidate: baseline.candidate,
      testBaseline: loadTestBaseline(),
      environment,
      browserVersion,
      fixture: {
        fixedNow: state?.fixedNow || null,
        populatedProject: state?.populatedProject || null,
        emptyProject: state?.emptyProject || null,
        tasks: state?.tasks || null,
      },
      summary,
      defects: {
        P0: failedChecks.filter((f) => f.priority === "P0"),
        P1: failedChecks.filter((f) => f.priority === "P1"),
        P2: failedChecks.filter((f) => f.priority === "P2"),
      },
      failedChecks,
      checks: rec.checks,
      axe: { ran: !SKIP_AXE, runs: axeResults },
      layout: { ran: !SKIP_LAYOUT, views: layoutResults },
      fatalError: fatalError ? String(fatalError.message || fatalError) : null,
      unverified: [],
      cleanup: {
        fixtureTempDirRemoved: !fixture?.reused,
        browserClosed: true,
        note: "Aborted before full report; temp dirs cleaned in finally.",
      },
    };
  }
  resultsPayload.durationMs = undefined;
  await writeJson(OUT_PATH, resultsPayload);
  const totals = rec.summary();
  console.log(
    `\nchecks: ${totals.pass} passed, ${totals.fail} failed, ${totals.skip} skipped, ${totals.warn} warnings`
  );
  if (failedChecks.length) {
    console.log("defects:");
    for (const [level, list] of Object.entries(
      resultsPayload.defects || {}
    )) {
      for (const item of list || []) {
        console.log(`  ${level} ${item.id}: ${item.error}`);
      }
    }
  }
  console.log(`results: ${relPath(OUT_PATH)}`);
}

process.exitCode = failedChecks.length > 0 || fatalError ? 1 : 0;
