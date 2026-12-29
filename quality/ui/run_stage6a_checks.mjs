#!/usr/bin/env node
/*
 * Stage 6A browser checks (task-157): simplified Overview/Approvals, 4-tab
 * workbench, progressive disclosure, shared confirm dialog for approval
 * non-positive choices, standard buttons/forms/states, layout/axe, write ledger.
 *
 * Read-only to the app. Writes .artifacts/ui/stage6a/checks.json (or --out <path>).
 * Refuses to overwrite the accepted checks path without --allow-accepted-overwrite.
 * P4/P6/P3/Hold/steer keep their 6A flows inside Goal & Controls (shared confirm
 * migration is 6B); 6A checks cover their reachability/unchanged behavior.
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

import {
  REPO_ROOT,
  assert,
  axeScan,
  environmentInfo,
  launchBrowser,
  layoutAudit,
  makeCheckRecorder,
  openActorPage,
  relPath,
  settle,
  startFixture,
  urlFor,
} from "./lib/harness.mjs";
import {
  WORKBENCH_TABS,
  confirmDialogCancel,
  confirmDialogFill,
  confirmDialogSubmit,
  isStage6a,
  openApprovalChoice,
  openDisclosure,
  openHandoffDetails,
  openProfileMenu,
  openWorkbenchTab,
  readConfirmDialog,
  waitConfirmClosed,
  waitConfirmDialog,
  waitWorkbenchReady,
} from "./lib/stage6a_nav.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage6a");
const CHECKS_PATH_DEFAULT = path.join(EVIDENCE_DIR, "checks.json");
const STARTED_AT = new Date().toISOString();
function parseCliArgs(argv) {
  const args = { out: "", allowAcceptedOverwrite: false, only: "", noLayout: false, noAxe: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--out") { args.out = argv[i + 1] || ""; i += 1; }
    else if (arg.startsWith("--out=")) args.out = arg.slice(6);
    else if (arg === "--allow-accepted-overwrite") args.allowAcceptedOverwrite = true;
    else if (arg === "--only") { args.only = argv[i + 1] || ""; i += 1; }
    else if (arg === "--no-layout") args.noLayout = true;
    else if (arg === "--no-axe") args.noAxe = true;
  }
  return args;
}
const CLI = parseCliArgs(process.argv.slice(2));
const CHECKS_PATH = CLI.out ? path.resolve(process.cwd(), CLI.out) : CHECKS_PATH_DEFAULT;
const WRITING_ACCEPTED = path.resolve(CHECKS_PATH) === path.resolve(CHECKS_PATH_DEFAULT);
if (WRITING_ACCEPTED && fs.existsSync(CHECKS_PATH_DEFAULT) && !CLI.allowAcceptedOverwrite) {
  throw new Error(`refusing to overwrite accepted Stage 6A checks ${relPath(CHECKS_PATH_DEFAULT)}; pass --out <path> or --allow-accepted-overwrite`);
}
const ONLY = CLI.only ? new Set(CLI.only.split(",").map((s) => s.trim()).filter(Boolean)) : null;
const shouldRun = (id) => !ONLY || ONLY.has(id);

let fixture;
let state;
let browser;
const rec = makeCheckRecorder();
const checksMeta = [];
const failures = [];
const allDiags = [];
const artifacts = { tabs: null, overview: null, approvals: null, confirm: null, overlay: null, states: null, layout: null, axe: null, writeLedger: null };
let currentCheckId = "";
const fixtures = { decisions: { accepted: [], rejected: [] }, apiDecisions: [] };

function writesOf(diag) {
  return (diag?.requests || []).filter((r) => !["GET", "HEAD", "OPTIONS"].includes(r.method));
}
function decisionPosts(diag) {
  return (diag?.requests || []).filter((r) => r.method === "POST" && /\/decisions$/.test(new URL(r.url).pathname));
}
function assertNoErrors(diag, { label, allow503 = false, allow409 = false, allowNetwork = false } = {}) {
  const allowed = [409, 503].filter((s) => (s === 503 && allow503) || (s === 409 && allow409));
  const http = (diag.httpErrors || []).filter((e) => !allowed.includes(e.status));
  const pageErrors = diag.pageErrors || [];
  const consoleErrors = (diag.consoleErrors || []).filter((m) => !allowed.some((s) => m.includes(String(s))) && !(allowNetwork && /net::ERR_FAILED|Failed to load resource: net::ERR_FAILED/.test(m)));
  assert(pageErrors.length === 0, `${label}: page errors ${JSON.stringify(pageErrors).slice(0, 400)}`);
  assert(http.length === 0, `${label}: unexpected HTTP ${JSON.stringify(http).slice(0, 400)}`);
  assert(consoleErrors.length === 0, `${label}: console errors ${JSON.stringify(consoleErrors).slice(0, 400)}`);
}

async function withPage(actor, options, fn) {
  const { context, page, diag } = await openActorPage(browser, state, actor, options);
  if (options?.routeSetup) await options.routeSetup(page, context);
  try {
    return await fn(page, diag, context);
  } finally {
    allDiags.push(diag);
    await context.close().catch(() => {});
  }
}

async function check(id, name, priority, fn) {
  if (!shouldRun(id)) return null;
  currentCheckId = id;
  const started = Date.now();
  try {
    const details = await fn();
    checksMeta.push({ id, name, priority, status: "passed", durationMs: Date.now() - started });
    rec.pass(id, name, details || null);
    return details;
  } catch (error) {
    const message = error && error.message ? error.message : String(error);
    checksMeta.push({ id, name, priority, status: "failed", durationMs: Date.now() - started, error: message });
    rec.fail(id, name, { error: message });
    failures.push({ id, name, error: message });
    return null;
  }
}

const taskId = (key) => state.tasks[key].taskId;
const approvalId = (key) => state.tasks[key].approvalId;
function taskUrl(key, extra = {}) {
  return urlFor(state, { project: "P9", task: taskId(key), lang: "en", theme: "light", ...extra });
}
function approvalUrl(key, extra = {}) {
  return urlFor(state, { project: "P9", task: taskId(key), approval: approvalId(key), lang: "en", theme: "light", ...extra });
}
async function api(actor, pathname, { method = "GET", body, idem } = {}) {
  const headers = { ...(state.actors?.[actor]?.headers || { "X-Actor": actor }), Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (idem) headers["Idempotency-Key"] = idem;
  const response = await fetch(`${state.coordinatorUrl}${pathname}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await response.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch { parsed = text; }
  return { status: response.status, body: parsed };
}

async function readUi(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && el.hidden !== true && (el.checkVisibility ? el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : (!el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden")) && el.getBoundingClientRect().height > 0);
    const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const tabs = qa('#consoleWorkspaceTabs [role="tab"][data-tab]').map((el) => ({ id: el.id, tab: el.getAttribute("data-tab"), text: (el.textContent || "").trim(), selected: el.getAttribute("aria-selected") === "true", tabindex: el.getAttribute("tabindex"), controls: el.getAttribute("aria-controls"), h: Math.round(el.getBoundingClientRect().height), visible: vis(el) }));
    const panels = qa("[data-tab-panel]").map((el) => ({ id: el.id, tab: el.getAttribute("data-tab-panel"), hidden: Boolean(el.hidden), visible: vis(el), role: el.getAttribute("role"), labelledby: el.getAttribute("aria-labelledby") }));
    const activeTab = tabs.find((t) => t.selected)?.tab || null;
    const activePanel = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
    const overview = q("#consoleWorkbenchOverview");
    const primary = q("#consoleOverviewPrimaryAction");
    const cards = qa("[data-overview-card]").map((c) => ({ card: c.getAttribute("data-overview-card"), id: c.id, text: txt(c).slice(0, 180), visible: vis(c) }));
    const meta = {};
    // Stage 6A header compaction: compat fields live in hidden #consoleOverviewCompat
    // inside #consoleWorkspace (visible currentStage/evidence remain in Overview).
    for (const el of qa("#consoleWorkspace [data-wb-overview]")) meta[el.getAttribute("data-wb-overview")] = (el.textContent || "").trim();
    const handoff = q("#consoleHandoff");
    const handoffDetails = q("#consoleOverviewHandoffDetails");
    const previewDetails = q("#consoleApprovalPreviewDetails");
    const noteDetails = q("#consoleReviewNoteDetails");
    const pre = q("#consoleApprovalPreflight");
    const choices = qa('#consoleApprovalChoices [data-wb-action="decide"]').map((b) => ({ choice: b.getAttribute("data-choice"), positive: b.getAttribute("data-positive-choice"), confirm: b.getAttribute("data-confirm"), destructive: b.getAttribute("data-destructive"), disabled: Boolean(b.disabled || b.getAttribute("aria-disabled") === "true"), text: (b.innerText || "").trim(), cls: typeof b.className === "string" ? b.className : "" }));
    const buttons = qa("button, [role='button']").filter(vis).map((b) => ({ id: b.id || "", text: (b.getAttribute("aria-label") || b.innerText || "").trim().slice(0, 50), cls: typeof b.className === "string" ? b.className : "", action: b.getAttribute("data-wb-action") || b.getAttribute("data-overview-action") || b.getAttribute("data-confirm-action") || "", disabled: Boolean(b.disabled || b.getAttribute("aria-disabled") === "true") }));
    // Primary buttons scoped to the active tab panel (the sidebar/topbar "New task"
    // button is outside the workspace tabs and not a panel primary).
    const primaryBtns = qa(".ac-btn-primary, .ac-primary").filter((b) => vis(b) && activePanel && activePanel.contains(b)).map((b) => ({ id: b.id || "", text: (b.innerText || "").trim().slice(0, 40) }));
    const globalPrimaryBtns = qa(".ac-btn-primary, .ac-primary").filter(vis).map((b) => ({ id: b.id || "", text: (b.innerText || "").trim().slice(0, 40) }));
    const activeText = txt(activePanel || document.body);
    return {
      url: location.href,
      tabFromUrl: new URLSearchParams(location.search).get("tab"),
      activeTab,
      tabs,
      panels,
      visiblePanels: panels.filter((p) => !p.hidden).map((p) => p.tab),
      focusId: document.activeElement?.id || "",
      focusTag: document.activeElement?.tagName || "",
      overview: {
        exists: Boolean(overview), visible: vis(overview), cards,
        hero: Boolean(q("#consoleOverviewHero")), heroVisible: vis(q("#consoleOverviewHero")),
        notices: (() => { const m = {}; for (const el of qa("#consoleTabPanel-overview [data-wb-overview]")) { if (vis(el)) m[el.getAttribute("data-wb-overview")] = (el.textContent || "").trim(); } return m; })(),
        cardsVisible: qa("[data-overview-card]").filter((c) => vis(c)).length,
        primary: primary ? { action: attr(primary, "data-overview-action"), text: (primary.innerText || "").trim(), cls: typeof primary.className === "string" ? primary.className : "", visible: vis(primary) } : null,
        noPrimary: txt(q("#consoleOverviewNoPrimary")),
        meta,
        blocked: q("#consoleWorkbenchBlockedReason") ? { exists: true, code: attr(q("#consoleWorkbenchBlockedReason"), "data-blocked-code"), text: txt(q("#consoleWorkbenchBlockedReason")) } : { exists: false },
        text: txt(overview),
        nullText: /\bnull\b|undefined/.test(txt(overview)),
        jargon: { P3: (txt(overview).match(/\bP3\b/g) || []).length, P4: (txt(overview).match(/\bP4\b/g) || []).length, P6: (txt(overview).match(/\bP6\b/g) || []).length, A1: (txt(overview).match(/\bA1\b/g) || []).length, A2: (txt(overview).match(/\bA2\b/g) || []).length, A3: (txt(overview).match(/\bA3\b/g) || []).length, Q9: (txt(overview).match(/\bQ9\b/g) || []).length, Q10: (txt(overview).match(/\bQ10\b/g) || []).length, AC01: (txt(overview).match(/\bAC01\b/g) || []).length },
        sopCard: Boolean(q("#consoleOverviewSopCard")), evidenceCard: Boolean(q("#consoleOverviewEvidenceCard")),
      },
      handoff: { count: qa("#consoleHandoff").length, parentDetails: Boolean(handoff?.closest("#consoleOverviewHandoffDetails")), detailsOpen: Boolean(handoffDetails?.open), summaryState: attr(q("#consoleOverviewHandoffSummary"), "data-wb-handoff-state"), text: txt(handoff) },
      approvals: {
        rows: qa("#consoleApprovalList [data-approval-row]").map((r) => ({ id: attr(r, "data-approval-id"), selected: attr(r, "data-selected"), state: attr(r, "data-state"), kind: attr(r, "data-kind"), executable: attr(r, "data-executable"), selectAction: attr(r.querySelector("[data-wb-action='select-approval']"), "data-wb-action"), selectCls: typeof r.querySelector("[data-wb-action='select-approval']")?.className === "string" ? r.querySelector("[data-wb-action='select-approval']").className : "" })),
        detail: q("#consoleApprovalDetail") ? { id: attr(q("#consoleApprovalDetail"), "data-approval-id"), state: attr(q("#consoleApprovalDetail"), "data-state"), canDecide: attr(q("#consoleApprovalDetail"), "data-can-decide"), visible: vis(q("#consoleApprovalDetail")) } : null,
        detailError: q("#consoleApprovalDetailError") ? { exists: true, visible: vis(q("#consoleApprovalDetailError")), role: attr(q("#consoleApprovalDetailError"), "role"), code: attr(q("#consoleApprovalDetailError"), "data-code"), text: txt(q("#consoleApprovalDetailError")), retry: Boolean(q("#consoleApprovalDetailRetry")) } : { exists: false },
        preflight: pre ? { exists: true, visible: vis(pre), state: attr(pre, "data-preflight-state"), decidable: attr(pre, "data-decidable"), positive: attr(pre, "data-positive-choice"), eligibility: attr(pre, "data-eligibility"), boundDigest: attr(pre, "data-bound-digest"), itemIds: qa("#consoleApprovalPreflight [data-preflight-item]").map((e) => attr(e, "data-preflight-item")), text: txt(pre) } : { exists: false },
        choices,
        choicesRole: attr(q("#consoleApprovalChoices"), "role"),
        preview: { exists: Boolean(q("#consoleApprovalPreview")), detailsOpen: Boolean(previewDetails?.open), summary: Boolean(q("#consoleApprovalPreviewSummary")), visible: Boolean(previewDetails?.open) && vis(q("#consoleApprovalPreview")), files: qa("#consoleApprovalPreviewFiles [data-preview-file]").length, textLen: (q("#consoleApprovalPreview")?.textContent || "").trim().length },
        review: { exists: Boolean(q("#consoleReviewNote")), detailsOpen: Boolean(noteDetails?.open), summary: Boolean(q("#consoleReviewNoteSummary")), visible: Boolean(noteDetails?.open) && vis(q("#consoleReviewNote")), honest: (q("#consoleReviewNoteHonest")?.textContent || "").trim(), inputVisible: Boolean(noteDetails?.open) && vis(q("#consoleReviewNoteInput")) },
        primaryBtns: primaryBtns.map((b) => b.text),
      },
      controls: {
        primaryBtns,
        globalPrimaryBtns,
        btnClassCounts: (() => { const m = {}; for (const b of buttons) for (const k of (b.cls || "").split(/\s+/).filter((x) => /^ac-(btn|button)/.test(x))) m[k] = (m[k] || 0) + 1; return m; })(),
        legacyButtonClass: buttons.filter((b) => /\bac-button\b/.test(b.cls)).length,
      },
      states: {
        goalUnavailable: q("#consoleGoalRevisionUnavailable") ? { visible: vis(q("#consoleGoalRevisionUnavailable")), text: txt(q("#consoleGoalRevisionUnavailable")), available: attr(q("#consoleGoalRevision"), "data-available") } : null,
        controlsUnavailable: q("#consoleControlsUnavailable") ? { visible: vis(q("#consoleControlsUnavailable")), text: txt(q("#consoleControlsUnavailable")), available: attr(q("#consoleControls"), "data-available") } : null,
        steerUnavailable: q("#consoleSteerUnavailable") ? { visible: vis(q("#consoleSteerUnavailable")), text: txt(q("#consoleSteerUnavailable")), available: attr(q("#consoleSteer"), "data-available") } : null,
        takeoverUnavailable: q("#consoleTakeoverUnavailable") ? { visible: vis(q("#consoleTakeoverUnavailable")), text: txt(q("#consoleTakeoverUnavailable")), available: attr(q("#consoleTakeover"), "data-available") } : null,
        holdUnavailable: q("#consoleHoldUnavailable") ? { visible: vis(q("#consoleHoldUnavailable")), text: txt(q("#consoleHoldUnavailable")) } : null,
      },
      activeText,
      scrollHeight: document.documentElement.scrollHeight,
    };
  });
}

async function openApprovalPage(page, key, { lang = "en", theme = "light" } = {}) {
  await page.goto(approvalUrl(key, { lang, theme }), { waitUntil: "domcontentloaded" });
  await waitWorkbenchReady(page);
  await openWorkbenchTab(page, "approvals");
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
  await page.waitForTimeout(550);
}

/** Stage 8: non-positive CORRECTION choices live in the closed Other choices disclosure. */
async function clickChoice(page, choice) {
  const direct = page.locator(`#consoleApprovalChoices [data-wb-action="decide"][data-choice="${choice}"]`).first();
  if ((await direct.count()) && (await direct.isVisible().catch(() => false))) { await direct.click(); return; }
  const other = page.locator("#consoleApprovalOtherChoices").first();
  if (await other.count()) {
    if (!(await other.evaluate((e) => Boolean(e.open)))) { await page.locator("#consoleApprovalOtherChoices > summary").first().click(); await page.waitForTimeout(350); }
  }
  const alt = page.locator(`#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="${choice}"]`).first();
  await alt.waitFor({ state: "visible", timeout: 8000 });
  await alt.click();
}

// Remaining checks are appended in stage6a_checks_part2.mjs (concatenated below in the build script).

async function main() {
  console.log("Stage 6A simplified workbench / confirm dialog / states browser checks");
  fixture = await startFixture({ extraArgs: ["--stage5"] });
  state = fixture.state;
  assert(Object.keys(state.tasks).length === 234, `expected 234 fixture tasks, got ${Object.keys(state.tasks).length}`);
  const launched = await launchBrowser();
  browser = launched.browser;

  // =====================================================================
  // S6A-F01 fixture/API/static contract
  // =====================================================================
  await check("S6A-F01", "Stage 6A fixture/static contract: 234 tasks; /console/core/ui.js served + SW precache (ac-web-shell-v4); tabs (#consoleWorkspaceTabs) + shared confirm (#consoleConfirmDialog) present; technical identifiers (/api/v1, Server headers, prefs ac.ui.v1.*, legacy ?legacy=1) unchanged; no new API routes; test files; no writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(`${state.webUrl}/?project=P9&view=tasks&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length > 0, null, { timeout: 25000 });
      await settle(page, { waitMs: 500 });
      const asset = await page.evaluate(async () => { const r = await fetch("/console/core/ui.js"); const t = await r.text(); return { status: r.status, len: t.length, ct: r.headers.get("content-type") || "" }; });
      assert(asset.status === 200 && asset.len > 5000, `ui.js asset ${JSON.stringify(asset)}`);
      const sw = await page.evaluate(async () => { const r = await fetch("/sw.js"); const t = await r.text(); return { status: r.status, text: t }; });
      assert(sw.status === 200 && /ac-web-shell-/.test(sw.text) && sw.text.includes("const CACHE_NAME = `${CACHE_PREFIX}v4`;") && sw.text.includes("/console/core/ui.js"), "SW cache/ui asset missing");
      const swCacheVersion = await page.evaluate(async () => (await fetch("/sw.js")).text());
      assert(/AC_WEB_SHELL_CACHE|caches\.open|CACHE_PREFIX/.test(swCacheVersion), "SW cache logic missing");
      const html = await (await fetch(`${state.webUrl}/?project=P9&lang=en&theme=light`)).text();
      assert(html.includes("Sinan"), "index brand Sinan missing");
      const resp = await page.evaluate(async () => { const r = await fetch("/api/v1/projects/P9/overview"); return { status: r.status, server: r.headers.get("server") || "" }; });
      assert(resp.status === 200 && /AgentConsistencyWebClient/.test(resp.server), `technical server header/route unchanged: ${JSON.stringify(resp)}`);
      const uiTest = path.join(REPO_ROOT, "clients/web/tests/ui_behavior.mjs");
      const webTest = path.join(REPO_ROOT, "clients/web/tests/web_cases/ui.py");
      assert(fs.existsSync(uiTest), "ui_behavior.mjs missing");
      const webSrc = fs.readFileSync(webTest, "utf8");
      assert(/test_ui_behavior_script/.test(webSrc) && /test_stage6a_static_contract/.test(webSrc), "Stage 6A web tests missing");
      await page.goto(taskUrl("s4Run01"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      const dom = await page.evaluate(() => ({ tabs: Boolean(document.querySelector("#consoleWorkspaceTabs") && document.querySelectorAll('#consoleWorkspaceTabs [role="tab"]').length === 4), confirm: Boolean(document.querySelector("#consoleConfirmDialog[role='alertdialog']")), nav: Boolean(document.querySelector("#consoleWorkbenchNav")) }));
      assert(dom.tabs && dom.confirm && !dom.nav, `Stage 6A DOM contract ${JSON.stringify(dom)}`);
      await page.goto(taskUrl("p4Running", { legacy: "1" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 20000 });
      const legacy = await page.evaluate(() => ({ legacy: document.body.classList.contains("legacy-mode"), tabsVisible: Boolean(document.querySelector("#consoleWorkspaceTabs")?.getClientRects().length), nav: Boolean(document.querySelector("#consoleWorkbenchNav")) }));
      assert(legacy.legacy && !legacy.tabsVisible && !legacy.nav, `legacy fallback ${JSON.stringify(legacy)}`);
      assertNoErrors(diag, { label: "S6A-F01" });
      assert(writesOf(diag).length === 0, "S6A-F01 wrote");
      return { asset, swVersion: "ac-web-shell-v4", dom, legacy };
    });
  });

  // =====================================================================
  // S6A-T01 tabs structure / default overview
  // =====================================================================
  await check("S6A-T01", "Tabs structure: #consoleWorkspaceTabs role=tablist; 4 tabs Overview/Approvals/Evidence & SOP/Goal & Controls (role=tab, aria-selected/controls, roving tabindex, 44px mobile); 4 panels role=tabpanel/aria-labelledby/data-tab-panel, hidden toggled, all kept in DOM; default Overview, URL omits tab; tabs DOM after header before panels; 11 section targets retained", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 500 });
      const ui = await readUi(page);
      assert(ui.tabs.length === 4 && JSON.stringify(ui.tabs.map((t) => t.tab)) === JSON.stringify(WORKBENCH_TABS), `tabs ${JSON.stringify(ui.tabs.map((t) => t.tab))}`);
      assert(JSON.stringify(ui.tabs.map((t) => t.text)) === JSON.stringify(["Overview", "Approvals", "Evidence & SOP", "Goal & Controls"]), `tab labels ${JSON.stringify(ui.tabs.map((t) => t.text))}`);
      assert(ui.tabs.every((t) => t.controls === `consoleTabPanel-${t.tab}`), "tab aria-controls");
      assert(ui.panels.length === 4 && ui.panels.every((p) => p.role === "tabpanel" && p.labelledby === `consoleTab-${p.tab}` && p.id === `consoleTabPanel-${p.tab}`), `panels ${JSON.stringify(ui.panels)}`);
      assert(ui.activeTab === "overview" && ui.visiblePanels.join(",") === "overview", `default ${JSON.stringify({ active: ui.activeTab, visible: ui.visiblePanels })}`);
      assert(ui.tabFromUrl === null, `default URL tab ${ui.tabFromUrl}`);
      assert(ui.tabs.find((t) => t.tab === "overview").tabindex === "0" && ui.tabs.filter((t) => t.tabindex === "0").length === 1 && ui.tabs.filter((t) => t.tab !== "overview").every((t) => t.tabindex === "-1"), "roving tabindex");
      const order = await page.evaluate(() => {
        const tabs = document.querySelector("#consoleWorkspaceTabs");
        const title = document.querySelector("#consoleWorkspaceTitle");
        const ov = document.querySelector("#consoleWorkbenchOverview");
        const pos = tabs.compareDocumentPosition(ov);
        return { beforeOverview: Boolean(pos & Node.DOCUMENT_POSITION_FOLLOWING), afterTitle: title ? Boolean(title.compareDocumentPosition(tabs) & Node.DOCUMENT_POSITION_FOLLOWING) : null };
      });
      assert(order.beforeOverview && order.afterTitle !== false, `tabs DOM order ${JSON.stringify(order)}`);
      const ids = ["consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleHandoff", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"];
      const present = await page.evaluate((list) => Object.fromEntries(list.map((id) => [id, Boolean(document.querySelector(`#${id}`))])), ids);
      assert(Object.values(present).every(Boolean), `section targets retained ${JSON.stringify(present)}`);
      assertNoErrors(diag, { label: "S6A-T01" });
      assert(writesOf(diag).length === 0, "T01 wrote");
      artifacts.tabs = { ...(artifacts.tabs || {}), structure: { tabs: ui.tabs.map((t) => t.tab), labels: ui.tabs.map((t) => t.text), panels: ui.panels.length } };
      return { tabs: ui.tabs.map((t) => t.tab), labels: ui.tabs.map((t) => t.text), panels: ui.panels.length, retained: ids.length };
    });
  });

  // =====================================================================
  // S6A-T02 tab switching / URL / deep links / default selection
  // =====================================================================
  await check("S6A-T02", "Tab switching & URL: click each tab → single selected/tabindex0, single visible panel, heading focus (#consoleTabHeading-*), URL ?tab= (overview omitted), panels retained; direct ?tab=evidence; invalid ?tab=bogus → overview normalized out; ?approval= and Review open Approvals with approval auto-selected; task switch resets to overview when no approval; Back returns to list", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 450 });
      const jumps = [];
      for (const tab of ["approvals", "evidence", "goal", "overview"]) {
        await page.locator(`#consoleTab-${tab}`).click();
        await page.waitForTimeout(tab === "evidence" ? 600 : 700);
        const ui = await readUi(page);
        assert(ui.activeTab === tab && ui.visiblePanels.join(",") === tab, `${tab}: active/visible ${JSON.stringify({ a: ui.activeTab, v: ui.visiblePanels })}`);
        assert(ui.tabs.filter((t) => t.selected).length === 1 && ui.tabs.filter((t) => t.tabindex === "0").length === 1, `${tab}: selected/tabindex`);
        assert(ui.focusId === `consoleTabHeading-${tab}`, `${tab}: heading focus ${ui.focusId}`);
        const wantUrl = tab === "overview" ? null : tab;
        assert(ui.tabFromUrl === wantUrl, `${tab}: URL tab ${JSON.stringify({ got: ui.tabFromUrl, want: wantUrl, url: ui.url })}`);
        jumps.push({ tab, focus: ui.focusId, urlTab: ui.tabFromUrl });
      }
      await page.goto(`${taskUrl("reviewA1")}&tab=evidence`, { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 550 });
      let ui = await readUi(page);
      assert(ui.activeTab === "evidence" && ui.visiblePanels.join(",") === "evidence" && ui.tabFromUrl === "evidence", `direct ?tab=evidence ${JSON.stringify({ a: ui.activeTab, v: ui.visiblePanels, t: ui.tabFromUrl })}`);
      await page.goto(`${taskUrl("reviewA1")}&tab=bogus`, { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 500 });
      ui = await readUi(page);
      assert(ui.activeTab === "overview" && ui.visiblePanels.join(",") === "overview" && ui.tabFromUrl === null, `invalid tab ${JSON.stringify({ a: ui.activeTab, t: ui.tabFromUrl, u: ui.url })}`);
      await page.goto(approvalUrl("p6Acceptance"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, approvalId("p6Acceptance"), { timeout: 20000 });
      await settle(page, { waitMs: 600 });
      ui = await readUi(page);
      assert(ui.activeTab === "approvals" && ui.approvals.detail?.id === approvalId("p6Acceptance") && ui.approvals.detail?.visible, `approval deep link ${JSON.stringify({ a: ui.activeTab, d: ui.approvals.detail })}`);
      await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.querySelectorAll("[data-needs-row]").length > 0, null, { timeout: 20000 });
      await settle(page, { waitMs: 500 });
      const target = state.tasks.pendingQuorumPartial;
      await page.locator(`[data-needs-row] [data-action="review"][data-approval-id="${target.approvalId}"]`).click();
      await waitWorkbenchReady(page);
      await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, target.approvalId, { timeout: 20000 });
      await settle(page, { waitMs: 500 });
      ui = await readUi(page);
      assert(ui.activeTab === "approvals" && ui.approvals.detail?.id === target.approvalId, `Review opens Approvals ${JSON.stringify({ a: ui.activeTab, d: ui.approvals.detail })}`);
      await page.goto(`${state.webUrl}/?project=P9&task=${taskId("bulk001")}&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 450 });
      ui = await readUi(page);
      assert(ui.activeTab === "overview" && ui.tabFromUrl === null, `task switch default overview ${JSON.stringify({ a: ui.activeTab, t: ui.tabFromUrl })}`);
      await page.locator("#consoleBackButton").click();
      // Back returns to the list view (Needs you by default for a directly-opened
      // task): task param cleared and list rows rendered.
      await page.waitForFunction(() => new URLSearchParams(location.search).get("task") === null && document.querySelectorAll("[data-task-row], [data-needs-row]").length > 0, null, { timeout: 20000 });
      await settle(page, { waitMs: 350 });
      const back = await readUi(page);
      assert(back.activeTab === null || back.activeTab === "overview", `back to list tab state ${back.activeTab}`);
      assertNoErrors(diag, { label: "S6A-T02" });
      assert(writesOf(diag).length === 0, "T02 wrote");
      artifacts.tabs = { ...(artifacts.tabs || {}), switching: jumps, deepLink: target.approvalId };
      return { jumps, deepApproval: target.approvalId, backToList: true };
    });
  });

  // =====================================================================
  // S6A-T03 keyboard / focus / mobile / legacy
  // =====================================================================
  await check("S6A-T03", "Tabs keyboard/focus/mobile/legacy: ArrowLeft/Right wrap + Home/End (automatic activation, focus heading), Enter on tab, roving tabindex; 390/320 tabs visible, fit within viewport, ≥44px targets, tap switches + heading focus; ?legacy=1 full legacy shell with no native tabs; native default hides legacy cards", "P0", async () => {
    const desktop = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 450 });
      // Activation moves focus to the panel heading (6A contract), so re-focus the
      // tablist tab before each roving-tabindex key (Arrow/Home/End).
      await page.locator("#consoleTab-overview").focus();
      await page.keyboard.press("ArrowRight");
      await page.waitForTimeout(500);
      let ui = await readUi(page);
      assert(ui.activeTab === "approvals" && ui.focusId === "consoleTabHeading-approvals", `ArrowRight ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      await page.locator("#consoleTab-approvals").focus();
      await page.keyboard.press("End");
      await page.waitForTimeout(500);
      ui = await readUi(page);
      assert(ui.activeTab === "goal" && ui.focusId === "consoleTabHeading-goal", `End ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      await page.locator("#consoleTab-goal").focus();
      await page.keyboard.press("ArrowRight");
      await page.waitForTimeout(500);
      ui = await readUi(page);
      assert(ui.activeTab === "overview" && ui.focusId === "consoleTabHeading-overview", `ArrowRight wrap ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      await page.locator("#consoleTab-overview").focus();
      await page.keyboard.press("ArrowLeft");
      await page.waitForTimeout(500);
      ui = await readUi(page);
      assert(ui.activeTab === "goal" && ui.focusId === "consoleTabHeading-goal", `ArrowLeft wrap ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      await page.locator("#consoleTab-goal").focus();
      await page.keyboard.press("Home");
      await page.waitForTimeout(500);
      ui = await readUi(page);
      assert(ui.activeTab === "overview" && ui.focusId === "consoleTabHeading-overview", `Home ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      await page.locator("#consoleTab-evidence").focus();
      await page.keyboard.press("Enter");
      await page.waitForTimeout(550);
      ui = await readUi(page);
      assert(ui.activeTab === "evidence" && ui.focusId === "consoleTabHeading-evidence", `Enter ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      assertNoErrors(diag, { label: "S6A-T03 desktop" });
      assert(writesOf(diag).length === 0, "T03 wrote");
      return { keyboard: ["ArrowRight", "End", "wrap", "ArrowLeft", "Home", "Enter"], finalTab: ui.activeTab };
    });
    const mobile = [];
    for (const [width, height] of [[390, 844], [320, 700]]) {
      mobile.push(
        await withPage("carol", { viewport: { width, height }, lang: "en", theme: "light" }, async (page, diag) => {
          await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
          await waitWorkbenchReady(page);
          await settle(page, { waitMs: 500 });
          const m = await readUi(page);
          assert(m.tabs.every((t) => t.visible) && m.tabs.length === 4, `${width}: tabs visible`);
          assert(m.tabs.every((t) => t.h >= 44 - 0.5), `${width}: tab heights ${JSON.stringify(m.tabs.map((t) => t.h))}`);
          const rect = await page.evaluate(() => { const r = document.querySelector("#consoleWorkspaceTabs").getBoundingClientRect(); return { x: Math.round(r.x), w: Math.round(r.width) }; });
          assert(rect.x >= -1 && rect.x + rect.w <= width + 1, `${width}: tablist outside viewport ${JSON.stringify(rect)}`);
          await page.locator("#consoleTab-goal").click();
          await page.waitForTimeout(750);
          const u = await readUi(page);
          assert(u.activeTab === "goal" && u.focusId === "consoleTabHeading-goal", `${width}: tap goal ${JSON.stringify({ a: u.activeTab, f: u.focusId })}`);
          const audit = await layoutAudit(page);
          assert(!audit.horizontalOverflow, `${width}: overflow ${audit.overflowPx}px`);
          assert(audit.smallConsoleTargets.length === 0, `${width}: <44px targets ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 5))}`);
          assertNoErrors(diag, { label: `S6A-T03 ${width}` });
          return { width, height, tabRect: rect, tabHeights: m.tabs.map((t) => t.h), active: u.activeTab };
        })
      );
    }
    const legacy = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("p4Running", { legacy: "1" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 20000 });
      await settle(page, { waitMs: 450 });
      const l = await page.evaluate(() => ({ legacy: document.body.classList.contains("legacy-mode"), tabsVisible: Boolean(document.querySelector("#consoleWorkspaceTabs")?.getClientRects().length), nav: Boolean(document.querySelector("#consoleWorkbenchNav")), nativeCards: Boolean(document.querySelector("#consoleGoalRevision")?.getClientRects().length), legacyTask: Boolean(document.querySelector("#legacyTaskSection")?.getClientRects().length) }));
      assert(l.legacy && !l.tabsVisible && !l.nav && l.legacyTask, `legacy unaffected ${JSON.stringify(l)}`);
      assertNoErrors(diag, { label: "S6A-T03 legacy" });
      assert(writesOf(diag).length === 0, "T03 legacy wrote");
      return l;
    });
    artifacts.tabs = { ...(artifacts.tabs || {}), keyboard: desktop, mobile, legacy };
    return { desktop, mobile, legacy };
  });

  // =====================================================================
  // S6A-T04 state retention across tabs / 5s refresh / task switch
  // =====================================================================
  await check("S6A-T04", "State retention: review-note text+refs and goal reason/requirement drafts survive tab switches; open disclosures & active tab survive 5s refresh; focus/drafts retained; task switch resolves default overview; panels hidden not destroyed; 0 writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await openApprovalPage(page, "reviewA1");
      await openDisclosure(page, "preview");
      await openDisclosure(page, "review-note");
      const noteText = "Stage 6A retention note with refs.";
      await page.locator("#consoleReviewNoteInput").fill(noteText);
      await page.locator('#consoleReviewNoteFiles button[data-review-file][data-path="web/index.html"]').first().click();
      await page.waitForTimeout(200);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(500);
      const goalReason = "Stage 6A goal draft retention reason.";
      const req = "Stage 6A retention requirement draft";
      await page.locator("#consoleGoalReason").fill(goalReason);
      await page.locator("#consoleGoalRequirement").fill(req);
      await openWorkbenchTab(page, "approvals");
      await page.waitForTimeout(400);
      let ui = await readUi(page);
      assert(ui.approvals.review.detailsOpen, "review note disclosure closed after tab switch");
      assert(ui.approvals.preview.detailsOpen, "preview disclosure closed after tab switch");
      await page.locator("#consoleReviewNoteInput").focus();
      await page.waitForTimeout(5800);
      ui = await readUi(page);
      const kept = await page.evaluate(() => ({ text: document.querySelector("#consoleReviewNoteInput")?.value || "", refs: [...document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]")].map((e) => e.getAttribute("data-ref")), previewOpen: Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open), noteOpen: Boolean(document.querySelector("#consoleReviewNoteDetails")?.open), focus: document.activeElement?.id || "", reason: document.querySelector("#consoleGoalReason")?.value || "", req: document.querySelector("#consoleGoalRequirement")?.value || "" }));
      assert(kept.text === noteText && kept.refs.includes("web/index.html"), `5s lost note/refs ${JSON.stringify(kept)}`);
      assert(kept.previewOpen && kept.noteOpen, `5s closed disclosures ${JSON.stringify({ p: kept.previewOpen, n: kept.noteOpen })}`);
      assert(kept.focus === "consoleReviewNoteInput", `5s focus ${kept.focus}`);
      assert(kept.reason === goalReason && kept.req === req, `5s lost goal draft ${JSON.stringify({ r: kept.reason, q: kept.req })}`);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(400);
      const goalAgain = await page.evaluate(() => ({ reason: document.querySelector("#consoleGoalReason")?.value || "", req: document.querySelector("#consoleGoalRequirement")?.value || "" }));
      assert(goalAgain.reason === goalReason && goalAgain.req === req, `tab switch lost goal draft ${JSON.stringify(goalAgain)}`);
      await page.waitForTimeout(5600);
      const tabAfter = await readUi(page);
      assert(tabAfter.activeTab === "goal" && tabAfter.visiblePanels.join(",") === "goal", `5s tab ${JSON.stringify({ a: tabAfter.activeTab, v: tabAfter.visiblePanels })}`);
      await page.goto(taskUrl("p3Holding"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 450 });
      const reset = await readUi(page);
      assert(reset.activeTab === "overview" && reset.tabFromUrl === null, `task switch reset ${JSON.stringify({ a: reset.activeTab, t: reset.tabFromUrl })}`);
      assertNoErrors(diag, { label: "S6A-T04" });
      assert(writesOf(diag).length === 0, "T04 wrote");
      artifacts.tabs = { ...(artifacts.tabs || {}), retention: { note: true, goal: true, refreshTab: tabAfter.activeTab, reset: reset.activeTab } };
      return { noteKept: true, goalKept: true, refreshTab: tabAfter.activeTab, resetTab: reset.activeTab };
    });
  });

  // =====================================================================
  // S6A-O01 Overview compact + primary action matrix + handoff disclosure
  // =====================================================================
  await check("S6A-O01", "Overview next-step hero (Stage 8): default Overview is the human next-step hero — data-wb-overview currentStage/waiting/next retained, hero visible, no visible equal cards (SOP/evidence cards live inside default-closed Progress & history / Evidence & SOP disclosures with content intact); blocked reason only on blocked task; single primary #consoleOverviewPrimaryAction matrix (reviewA1→review-approval, blockedLease→open-evidence, p3Holding→revise-goal, s4Run01→guide, done/bulk001→none); primary clicks switch to Approvals / Goal / Evidence and focus the live steer input; handoff once inside its disclosure; no blank forms; 0 writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const cases = [];
      const expected = [
        ["reviewA1", "review-approval"],
        ["blockedLease", "open-evidence"],
        ["p3Holding", "revise-goal"],
        ["s4Run01", "guide"],
        ["done", null],
        ["bulk001", null],
      ];
      for (const [key, action] of expected) {
        await page.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await settle(page, { waitMs: 650 });
        const ui = await readUi(page);
        assert(ui.overview.exists && ui.overview.visible, `${key}: overview not visible`);
        assert(ui.overview.heroVisible, `${key}: next-step hero #consoleOverviewHero missing/not visible`);
        const n = ui.overview.notices;
        assert(n.currentStage && n.currentStage.length > 2 && n.waiting && n.waiting.length > 2 && n.next && n.next.length > 2, `${key}: hero currentStage/waiting/next missing: ${JSON.stringify(n)}`);
        assert(ui.overview.cardsVisible === 0, `${key}: overview cards visible by default (must be inside closed disclosures): ${ui.overview.cardsVisible}`);
        assert(ui.overview.sopCard && ui.overview.evidenceCard, `${key}: SOP/evidence cards missing (disclosure content)`);
        assert(Boolean(ui.overview.meta.title) && Boolean(ui.overview.meta.phase) && Boolean(ui.overview.meta.goalVersion), `${key}: overview compat meta ${JSON.stringify(ui.overview.meta)}`);
        assert(ui.controls.primaryBtns.length === (action ? 1 : 0), `${key}: primary buttons ${JSON.stringify(ui.controls.primaryBtns)} (want ${action ? 1 : 0})`);
        if (action) {
          assert(ui.overview.primary && ui.overview.primary.action === action && ui.overview.primary.cls.includes("ac-btn-primary"), `${key}: primary action ${JSON.stringify(ui.overview.primary)} want ${action}`);
        } else {
          assert(!ui.overview.primary, `${key}: unexpected primary ${JSON.stringify(ui.overview.primary)}`);
          assert(ui.overview.noPrimary.length > 5, `${key}: no-primary note missing`);
        }
        if (key === "blockedLease") assert(ui.overview.blocked.exists && ui.overview.blocked.text.length > 5, `blocked reason missing ${JSON.stringify(ui.overview.blocked)}`);
        else assert(!ui.overview.blocked.exists, `${key}: unexpected blocked reason`);
        // Handoff shown once inside the Overview disclosure (reviewA1 has a handoff); evidence/SOP cards open on demand.
        if (key === "reviewA1") {
          assert(ui.handoff.count === 1 && ui.handoff.parentDetails && !ui.handoff.detailsOpen, `handoff disclosure ${JSON.stringify(ui.handoff)}`);
          await page.locator("#consoleOverviewProgressDetails > summary").click();
          await page.waitForTimeout(350);
          const prog = await page.evaluate(() => { const c = document.querySelector("#consoleOverviewSopCard"); const vis = c ? c.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : false; return { vis, text: (c?.innerText || "").replace(/\s+/g, " ").trim() }; });
          assert(prog.vis && prog.text.length > 5, `Progress & history disclosure did not reveal SOP card: ${JSON.stringify(prog).slice(0, 200)}`);
          await page.locator("#consoleOverviewEvidenceDetails > summary").click();
          await page.waitForTimeout(350);
          const evi = await page.evaluate(() => { const c = document.querySelector("#consoleOverviewEvidenceCard"); const vis = c ? c.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : false; return { vis, text: (c?.innerText || "").replace(/\s+/g, " ").trim() }; });
          assert(evi.vis && evi.text.length > 5, `Evidence & SOP disclosure did not reveal evidence card: ${JSON.stringify(evi).slice(0, 200)}`);
          await page.locator("#consoleOverviewProgressDetails > summary").click();
          await page.locator("#consoleOverviewEvidenceDetails > summary").click();
          await page.locator("#consoleOverviewTechnicalDetailsSummary").click();
          await openHandoffDetails(page);
          await page.waitForTimeout(350);
          const h = await readUi(page);
          assert(h.handoff.detailsOpen && h.handoff.text.includes("run-"), `handoff expanded text missing: ${h.handoff.text.slice(0, 80)}`);
          await page.locator("#consoleOverviewHandoffSummary").click();
          await page.waitForTimeout(250);
          const h2 = await readUi(page);
          assert(!h2.handoff.detailsOpen, "handoff disclosure did not collapse");
        }
        cases.push({ key, action: ui.overview.primary?.action || null, primaryCount: ui.controls.primaryBtns.length, cardsVisible: ui.overview.cardsVisible, notices: Object.keys(n) });
      }
      // Primary click → switches to Approvals and selects default pending approval.
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 600 });
      await page.locator("#consoleOverviewPrimaryAction").click();
      await page.waitForTimeout(800);
      let ui = await readUi(page);
      assert(ui.activeTab === "approvals" && ui.approvals.detail?.id === approvalId("reviewA1"), `review-approval primary ${JSON.stringify({ a: ui.activeTab, d: ui.approvals.detail })}`);
      assert(ui.focusId === "consoleTabHeading-approvals", `primary focus ${ui.focusId}`);
      // p3Holding revise-goal → Goal tab; blockedLease open-evidence → Evidence tab.
      await page.goto(taskUrl("p3Holding"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 600 });
      await page.locator("#consoleOverviewPrimaryAction").click();
      await page.waitForTimeout(750);
      ui = await readUi(page);
      assert(ui.activeTab === "goal" && ui.focusId === "consoleTabHeading-goal", `revise-goal primary ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      await page.goto(taskUrl("blockedLease"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 600 });
      await page.locator("#consoleOverviewPrimaryAction").click();
      await page.waitForTimeout(750);
      ui = await readUi(page);
      assert(ui.activeTab === "evidence" && ui.focusId === "consoleTabHeading-evidence", `open-evidence primary → evidence ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      await page.goto(taskUrl("s4Run01"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 600 });
      await page.locator("#consoleOverviewPrimaryAction").click();
      await page.waitForTimeout(750);
      ui = await readUi(page);
      assert(ui.activeTab === "goal" && ui.focusId === "consoleSteerInput", `guide primary → steer input ${JSON.stringify({ a: ui.activeTab, f: ui.focusId })}`);
      // No unavailable blank forms on the default Overview (none of the Goal/Controls forms leak into Overview).
      const blank = await page.evaluate(() => [...document.querySelectorAll("#consoleTabPanel-overview input, #consoleTabPanel-overview textarea, #consoleTabPanel-overview select")].filter((el) => el.getClientRects().length > 0 && !el.disabled && !el.closest("[hidden]")).length);
      assert(blank === 0, `overview has ${blank} editable form controls`);
      assertNoErrors(diag, { label: "S6A-O01" });
      assert(writesOf(diag).length === 0, "O01 wrote");
      artifacts.overview = { cases, primaryClick: ["approvals", "goal", "evidence", "steer"], disclosures: ["Progress & history", "Evidence & SOP"], cardsDefaultVisible: 0 };
      return { cases, primaryClicks: ["review-approval", "revise-goal", "open-evidence", "guide"], handoffOnce: true, cardsDefaultVisible: 0 };
    });
  });

  await check("S6A-O02", "Overview copy/i18n (Stage 8 hero): en/zh labels for tabs/hero/primary actions; zh tab labels 概览/审批/证据与 SOP/目标与控制; no bare internal codes (P3/P4/P6/A1/A2/A3/Q9/Q10/AC01) in default Overview; no literal null/undefined; evidence card not duplicated; DONE/QUEUED honest compact states; dark/390 readable", "P1", async () => {
    const en = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      for (const key of ["reviewA1", "p3Holding", "done", "bulk001", "s4Run01"]) {
        await page.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await settle(page, { waitMs: 550 });
        const ui = await readUi(page);
        assert(!ui.overview.nullText, `${key}: literal null/undefined in overview: ${ui.overview.text.slice(0, 200)}`);
        const codes = Object.entries(ui.overview.jargon).filter(([, n]) => n > 0);
        assert(codes.length === 0, `${key}: internal codes in default overview: ${JSON.stringify(codes)} :: ${ui.overview.text.slice(0, 240)}`);
        assert(ui.overview.text.split("No evidence bundle yet").length - 1 <= 1, `${key}: duplicate evidence copy`);
      }
      assertNoErrors(diag, { label: "S6A-O02 en" });
      assert(writesOf(diag).length === 0, "O02 wrote");
      return { enChecked: 5 };
    });
    const zh = await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page, diag) => {
      await page.goto(taskUrl("reviewA1", { lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await settle(page, { waitMs: 650 });
      const ui = await readUi(page);
      assert(JSON.stringify(ui.tabs.map((t) => t.text)) === JSON.stringify(["概览", "审批", "证据与 SOP", "目标与控制"]), `zh tabs ${JSON.stringify(ui.tabs.map((t) => t.text))}`);
      const codes = Object.entries(ui.overview.jargon).filter(([, n]) => n > 0);
      assert(codes.length === 0, `zh overview internal codes ${JSON.stringify(codes)} :: ${ui.overview.text.slice(0, 200)}`);
      assert(!ui.overview.nullText, "zh overview null/undefined");
      assert(/[\u4e00-\u9fff]/.test(ui.overview.text), "zh overview not localized");
      const audit = await layoutAudit(page);
      assert(!audit.horizontalOverflow, `zh 390 overflow ${audit.overflowPx}px`);
      assertNoErrors(diag, { label: "S6A-O02 zh" });
      assert(writesOf(diag).length === 0, "O02 zh wrote");
      return { zhTabs: ui.tabs.map((t) => t.text), overview: ui.overview.text.slice(0, 120) };
    });
    return { en, zh };
  });

  // =====================================================================
  // S6A-H01 workspace header quality + Overview dedupe + confirm subtitle
  // =====================================================================
  await check("S6A-H01", "Header compaction & Overview dedupe: single-source header (#consoleWorkspaceDetails: title once, phase badge only, decision facts in the approval card, compact header, contextual note only, no stale intro/'No approval loaded', compact Legacy cards/Legacy console actions); no overlapping/clipped header text at 1440/390/320 and 1024; Overview has no visible h2/title/phase row duplicating the header (#consoleWorkbenchOverviewTitle is sr-only); DONE/QUEUED Overview hides the handoff disclosure and shows no 'No handoff recorded'; confirm subtitle shows the scenario and type while the selected approval stays bound; 0 writes", "P0", async () => {
    const headerInfo = (page) => page.evaluate(() => {
      const q = (s) => document.querySelector(s);
      const qa = (s) => [...document.querySelectorAll(s)];
      const vis = (el) => Boolean(el && el.hidden !== true && (el.checkVisibility ? el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : (!el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden")) && el.getBoundingClientRect().height > 0);
      const norm = (s) => String(s || "").replace(/\s+/g, " ").trim();
      const header = q(".ac-workspace-head, #consoleWorkspaceHead, #consoleWorkspaceHeader") || (() => { const ws = q("#consoleWorkspace"); if (!ws) return null; for (const ch of [...ws.children]) { if (ch.id === "consoleWorkspaceTabs") break; if (vis(ch)) return ch; } return null; })();
      if (!header) return { exists: false };
      const hr = header.getBoundingClientRect();
      const tabs = q("#consoleWorkspaceTabs");
      const tr = tabs ? tabs.getBoundingClientRect() : null;
      const leaves = qa("h1, h2, p, span, strong, small, time, a, button, em, div", header).filter((el) => {
        if (!vis(el)) return false;
        if (el.closest("#consoleWorkspaceTabs")) return false; // tablist scrolls horizontally on mobile; not header text
        if (el.closest("#consoleDeepLinkNotice")) return false; // Stage 8 fixed overlay toast (not header layout text)
        if (el.closest("[aria-hidden='true']")) return false;
        const t = norm(el.innerText || el.textContent);
        if (!t) return false;
        return ![...el.children].some((c) => vis(c) && norm(c.innerText || c.textContent).length > 0);
      }).map((el) => { const r = el.getBoundingClientRect(); return { id: el.id || "", cls: typeof el.className === "string" ? el.className.slice(0, 40) : "", tag: el.tagName, text: norm(el.innerText || el.textContent).slice(0, 60), left: Math.round(r.left), right: Math.round(r.right), top: Math.round(r.top), bottom: Math.round(r.bottom), w: Math.round(r.width), h: Math.round(r.height) }; });
      const overlaps = [];
      for (let i = 0; i < leaves.length; i += 1) for (let j = i + 1; j < leaves.length; j += 1) {
        const a = leaves[i], b = leaves[j];
        const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (ix > 2 && iy > 2) overlaps.push({ a: a.id || a.cls || a.text, b: b.id || b.cls || b.text, ix, iy });
      }
      const clipping = leaves.filter((l) => l.left < -1 || l.right > window.innerWidth + 1).map((l) => ({ id: l.id || l.cls, text: l.text.slice(0, 30), left: l.left, right: l.right, vw: window.innerWidth }));
      const headerText = norm(header.innerText);
      const title = norm(q("#consoleWorkspaceTitle")?.textContent);
      const activePanel = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
      const overviewPanel = q("#consoleTabPanel-overview");
      const scopeText = norm(`${header.innerText || ""} ${activePanel?.innerText || ""}`);
      const titleCount = title ? scopeText.split(title).length - 1 : 0;
      const headerTitleCount = title ? headerText.split(title).length - 1 : 0;
      const ov = q("#consoleWorkbenchOverview");
      const ovText = norm(ov?.innerText);
      const ovTitleEl = q("#consoleWorkbenchOverviewTitle");
      const ovTitleClass = typeof ovTitleEl?.className === "string" ? ovTitleEl.className : "";
      const overviewH2Visible = qa("#consoleTabPanel-overview h2").filter((h) => {
        if (!vis(h)) return false;
        if (h.id === "consoleTabHeading-overview") return false;
        if (/ac-sr-only/.test(typeof h.className === "string" ? h.className : "")) return false;
        if (norm(h.innerText || h.textContent).length === 0) return false;
        const d = h.closest("details");
        if (d && !d.open) return false; // collapsed disclosure content (handoff) is not visible
        return true;
      }).length;
      const visibleOverviewMeta = qa("#consoleTabPanel-overview [data-wb-overview]").filter((e) => vis(e)).map((e) => e.getAttribute("data-wb-overview"));
      const approvalChip = q("#consoleWorkspaceApproval");
      const chipVisible = Boolean(approvalChip && vis(approvalChip));
      const handoffDetails = q("#consoleOverviewHandoffDetails");
      const handoffVisible = Boolean(handoffDetails && vis(handoffDetails));
      const handoffNoneText = /\(No handoff recorded|No handoff|未记录交接|无交接\)/i.test(norm(document.body.innerText));
      const note = q("#consoleWorkspaceNote");
      return {
        exists: true,
        headerHeight: Math.round(hr.height),
        headerTextLen: headerText.length,
        headerText: headerText.slice(0, 320),
        tabsTop: tr ? Math.round(tr.top) : null,
        headerBottom: Math.round(hr.bottom),
        tabsVisible: Boolean(tabs && vis(tabs)),
        leaves: leaves.length,
        overlaps: overlaps.slice(0, 8),
        clipping,
        title,
        titleCount,
        headerTitleCount,
        ovHasTitle: title ? ovText.includes(title) : false,
        overviewH2Visible,
        visibleOverviewMeta,
        ovTitleSrOnly: Boolean(ovTitleEl) && /ac-sr-only/.test(ovTitleClass),
        ovTitleExists: Boolean(ovTitleEl),
        staleIntro: /The native task workbench|shown below|Legacy operation cards remain available|Legacy controls area in the native workspace|No approval loaded|尚未加载审批/i.test(headerText),
        dupWaiting: norm(q("#consoleOverviewWaiting")?.innerText).length > 25 && headerText.includes(norm(q("#consoleOverviewWaiting")?.innerText)),
        oldApprovalCopy: /approval\s+approval-\d+\s+pending/i.test(headerText),
        oldRecordedCopy: /\d+\s+of\s+\d+\s+approvals?\s+recorded/i.test(headerText),
        chipVisible,
        chipText: chipVisible ? norm(approvalChip.innerText).slice(0, 180) : "",
        approvalIdCountHeader: (headerText.match(/approval-\d+/g) || []).length,
        quorumInChip: chipVisible ? /\d+\s*(?:of|\/)\s*\d+/.test(norm(approvalChip.innerText)) : false,
        countdownInChip: chipVisible ? /(remaining|\d+\s*[smh]\b|\d+:\d+|秒|分钟)/i.test(norm(approvalChip.innerText)) : false,
        kindBadgeInChip: chipVisible ? /(Approval|审批).*(CORRECTION|FINAL|pending|PENDING|Correction|Acceptance)/i.test(norm(approvalChip.innerText)) : false,
        metaText: norm(q("#consoleWorkspaceMeta")?.innerText).slice(0, 220),
        metaVisible: Boolean(q("#consoleWorkspaceMeta") && vis(q("#consoleWorkspaceMeta"))),
        metaHasCreator: /Creator/i.test(norm(q("#consoleWorkspaceMeta")?.innerText)),
        metaHasScenario: /Scenario/i.test(norm(q("#consoleWorkspaceMeta")?.innerText)),
        metaHasUpdated: /Updated/i.test(norm(q("#consoleWorkspaceMeta")?.innerText)),
        legacyToggle: Boolean(q("#consoleLegacyCardsToggle") && vis(q("#consoleLegacyCardsToggle"))),
        legacyToggleText: norm(q("#consoleLegacyCardsToggle")?.innerText),
        legacyLink: Boolean(q("#consoleWorkspaceLegacyLink") && vis(q("#consoleWorkspaceLegacyLink"))),
        legacyLinkText: norm(q("#consoleWorkspaceLegacyLink")?.innerText),
        noteVisible: Boolean(note && vis(note)),
        noteText: note ? norm(note.innerText).slice(0, 160) : "",
        handoffDetailsExists: Boolean(handoffDetails),
        handoffVisible,
        handoffHiddenAttr: handoffDetails ? Boolean(handoffDetails.hidden) : null,
        handoffOpen: Boolean(handoffDetails?.open),
        handoffNoneTextVisible: handoffNoneText,
        overviewText: ovText.slice(0, 200),
      };
    });
    const cases = [];
    for (const [key, w, h, lang, theme, expectChip] of [
      ["reviewA1", 1440, 900, "en", "light", true],
      ["reviewA1", 1024, 768, "en", "light", true],
      ["reviewA1", 390, 844, "zh", "dark", true],
      ["reviewA1", 320, 700, "en", "light", true],
      ["p3Holding", 1440, 900, "en", "light", false],
      ["s4Run01", 1440, 900, "en", "light", false],
      ["s4Run01", 390, 844, "en", "light", false],
    ]) {
      await withPage("carol", { viewport: { width: w, height: h }, lang, theme }, async (page, diag) => {
        await page.goto(taskUrl(key, { lang, theme }), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await page.waitForTimeout(650);
        const info = await headerInfo(page);
        const label = `${key}/${w}/${lang}/${theme}`;
        assert(info.exists, `${label}: workspace header missing`);
        assert(info.tabsVisible && info.headerBottom <= info.tabsTop + 2, `${label}: header overlaps tabs (headerBottom=${info.headerBottom}, tabsTop=${info.tabsTop})`);
        assert(info.overlaps.length === 0, `${label}: overlapping header text ${JSON.stringify(info.overlaps)} :: ${info.headerText.slice(0, 200)}`);
        assert(info.clipping.length === 0, `${label}: clipped header text ${JSON.stringify(info.clipping)}`);
        assert(!info.staleIntro && !info.dupWaiting && !info.oldApprovalCopy, `${label}: stale/duplicated header copy: ${info.headerText.slice(0, 260)}`);
        assert(info.headerTitleCount === 1, `${label}: header title count ${info.headerTitleCount}`);
        assert(info.title.length > 0 && info.titleCount === 1, `${label}: task title "${info.title}" appears ${info.titleCount}x across header+active tab (want 1)`);
        // Overview dedupe: no visible h2, no title, no visible phase/title meta row; sr-only compat title.
        assert(info.overviewH2Visible === 0, `${label}: visible h2 inside Overview panel (${info.overviewH2Visible})`);
        assert(!info.ovHasTitle, `${label}: Overview repeats the task title: ${info.overviewText.slice(0, 160)}`);
        assert(!info.visibleOverviewMeta.includes("title") && !info.visibleOverviewMeta.includes("phase"), `${label}: visible Overview title/phase meta row: ${JSON.stringify(info.visibleOverviewMeta)}`);
        assert(info.ovTitleExists && info.ovTitleSrOnly, `${label}: #consoleWorkbenchOverviewTitle missing/not sr-only (${JSON.stringify({ e: info.ovTitleExists, sr: info.ovTitleSrOnly })} :: ${info.overviewText.slice(0, 120)})`);
        // Stage 8: visible header is compact and clean — no approval chip/id/quorum/countdown, no meta row, no legacy/dev links in the header.
        assert(!info.chipVisible && info.approvalIdCountHeader === 0, `${label}: approval chip/id still in visible header: ${JSON.stringify({ v: info.chipVisible, ids: info.approvalIdCountHeader, t: info.headerText.slice(0, 100) })}`);
        assert(info.metaVisible === false, `${label}: header meta row still visible`);
        assert(!info.legacyToggle && !info.legacyLink, `${label}: legacy actions still in visible header (toggle=${info.legacyToggle}, link=${info.legacyLink})`);
        const stage8Chrome = await page.evaluate(() => ({ toast: Boolean(document.querySelector("#consoleDeepLinkNotice")?.checkVisibility?.({ checkOpacity: true, checkVisibilityCSS: true })), dismiss: Boolean(document.querySelector("#consoleDeepLinkDismiss")), legacyInMenu: Boolean(document.querySelector("#consoleLegacyCardsToggle") && document.querySelector("#consoleLegacyLink")) }));
        assert(stage8Chrome.toast && stage8Chrome.dismiss && stage8Chrome.legacyInMenu, `${label}: Stage 8 chrome missing (toast/menu legacy): ${JSON.stringify(stage8Chrome)}`);
        if (expectChip) {
          // Approval id / quorum / countdown live in the Approvals decision card, not the header.
          await openWorkbenchTab(page, "approvals");
          await page.waitForTimeout(500);
          const card = await page.evaluate(() => { const q = (s) => document.querySelector(s); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); return { id: q("#consoleApprovalDetail")?.getAttribute("data-approval-id") || "", text: t(q("#consoleApprovalDetail")), quorum: t(q("#consoleApprovalQuorum")), countdown: t(q("#consoleApprovalCountdown")), status: t(q("#consoleApprovalStatus")), counts: (t(q("#consoleApprovalDetail")).match(/approval-\d+/g) || []) }; });
          assert(card.id === approvalId(key), `${label}: decision card data-approval-id ${JSON.stringify(card.id)}`);
          assert(/approver|approval|people|quorum|审批|批准|人/i.test(card.quorum) && /expires|remaining|min|分钟后|过期|分钟/i.test(card.countdown), `${label}: decision card missing quorum/countdown: ${JSON.stringify({ q: card.quorum, c: card.countdown })}`);
          // Approval id is audit detail: still findable in the on-demand Technical details (default card is human-only).
          await page.locator("#consoleApprovalTechnicalDetails > summary").click();
          await page.waitForTimeout(400);
          const techText = await page.evaluate(() => (document.querySelector("#consoleApprovalTechnicalDetails")?.innerText || "").replace(/\s+/g, " "));
          assert(techText.includes(approvalId(key)), `${label}: approval id missing from Technical details: ${techText.slice(0, 120)}`);
          await page.locator("#consoleApprovalTechnicalDetails > summary").click();
          await page.waitForTimeout(250);
          await openWorkbenchTab(page, "overview");
          await page.waitForTimeout(300);
        }
        assert(info.headerHeight <= 460, `${label}: header still tall (${info.headerHeight}px)`);
        // Handoff with data: disclosure present, collapsed by default (reviewA1 has handoff); none for RUNNING/HOLDING.
        if (key === "reviewA1") {
          assert(!info.handoffVisible && !info.handoffHiddenAttr && !info.handoffOpen,
                 `${label}: handoff must be inside closed technical details`);
          await page.locator("#consoleOverviewTechnicalDetailsSummary").click();
          assert(await page.locator("#consoleOverviewHandoffSummary").isVisible() && !info.handoffOpen, `${label}: handoff disclosure should be collapsed summary (visible=${info.handoffVisible}, open=${info.handoffOpen})`);
          await page.locator("#consoleOverviewHandoffSummary").click();
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleOverviewHandoffDetails")?.open), null, { timeout: 8000 });
          await page.waitForTimeout(350);
          const expanded = await page.evaluate(() => ({ text: (document.querySelector("#consoleHandoff")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 400), state: document.querySelector("#consoleHandoff")?.getAttribute("data-handoff-state") || "", open: Boolean(document.querySelector("#consoleOverviewHandoffDetails")?.open) }));
          assert(expanded.open && expanded.text.length > 20 && /handoff/i.test(expanded.text) && (expanded.state === "ok" || /run-|prior run/i.test(expanded.text)), `${label}: expanded handoff missing content: ${JSON.stringify(expanded)}`);
        }
        assertNoErrors(diag, { label: `S6A-H01 ${label}` });
        cases.push({ key, vp: `${w}x${h}`, lang, theme, headerHeight: info.headerHeight, headerTextLen: info.headerTextLen, overlaps: 0, titleCount: info.titleCount, approvalIdCountHeader: info.approvalIdCountHeader, chipText: info.chipText, noteVisible: info.noteVisible, noteText: info.noteText, metaText: info.metaText });
      });
    }
    // DONE/QUEUED: handoff disclosure hidden, no "No handoff recorded" row.
    for (const [key, w, h, lang, theme] of [["done", 1440, 900, "en", "light"], ["bulk001", 390, 844, "zh", "dark"]]) {
      await withPage("carol", { viewport: { width: w, height: h }, lang, theme }, async (page, diag) => {
        await page.goto(taskUrl(key, { lang, theme }), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await page.waitForTimeout(650);
        const info = await headerInfo(page);
        const label = `${key}/${w}/${lang}/${theme}`;
        assert(info.exists && info.overlaps.length === 0 && info.clipping.length === 0, `${label}: header overlap/clip`);
        assert(!info.handoffVisible, `${label}: handoff disclosure should be hidden when no handoff (visible=${info.handoffVisible})`);
        assert(!info.handoffNoneTextVisible, `${label}: "No handoff recorded" row visible for no-handoff task`);
        assert(!info.chipVisible && info.approvalIdCountHeader === 0, `${label}: unexpected approval chip for ${key}`);
        assertNoErrors(diag, { label: `S6A-H01 ${label}` });
        cases.push({ key, vp: `${w}x${h}`, lang, theme, headerHeight: info.headerHeight, handoffHidden: true, approvalChip: false });
      });
    }
    // The dialog describes the scenario and action. Its approval identity stays in the binding.
    const confirm = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await openApprovalPage(page, "a1Decision");
      await clickChoice(page, "CANCEL");
      await waitConfirmDialog(page);
      const dlg = await readConfirmDialog(page);
      const aid = approvalId("a1Decision");
      const full = `${dlg.title} ${dlg.summary} ${(dlg.consequences || []).join(" ")}`;
      assert(dlg.visible && !full.includes(aid) && /^.+ · .+$/.test(dlg.summary) &&
             await page.locator("#consoleApprovalDetail").getAttribute("data-approval-id") === aid,
             `unexpected human summary or approval binding "${aid}": ${JSON.stringify({ t: dlg.title, s: dlg.summary })}`);
      assert(!/Approval\s+approval-\d+/i.test(full), `confirm still doubles Approval: ${JSON.stringify({ t: dlg.title, s: dlg.summary })}`);
      assert(full.length > aid.length + 4 && /(Correction|Acceptance|FINAL|CORRECTION|Return|Cancel|veto)/i.test(full), `confirm missing kind/descriptor: ${JSON.stringify({ t: dlg.title, s: dlg.summary })}`);
      assert(/veto/i.test(dlg.title) && dlg.title !== dlg.summary, `confirm title/summary ${JSON.stringify({ t: dlg.title, s: dlg.summary })}`);
      assert(decisionPosts(diag).length === 0, "confirm subtitle check posted");
      const en = { title: dlg.title, summary: dlg.summary };
      await confirmDialogCancel(page, { via: "escape" });
      await page.goto(approvalUrl("a1Decision", { lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
      await page.waitForTimeout(500);
      await clickChoice(page, "CANCEL");
      await waitConfirmDialog(page);
      const zhDlg = await readConfirmDialog(page);
      const zhFull = `${zhDlg.title} ${zhDlg.summary} ${(zhDlg.consequences || []).join(" ")}`;
      assert(!zhFull.includes(aid) && /^.+ · .+$/.test(zhDlg.summary) &&
             await page.locator("#consoleApprovalDetail").getAttribute("data-approval-id") === aid,
             `unexpected zh summary or binding: ${JSON.stringify({ t: zhDlg.title, s: zhDlg.summary })}`);
      assert(!/审批\s*approval-/i.test(zhFull), `zh confirm repeats 审批: ${JSON.stringify({ t: zhDlg.title, s: zhDlg.summary })}`);
      assert(decisionPosts(diag).length === 0, "zh confirm subtitle check posted");
      await confirmDialogCancel(page, { via: "escape" });
      assertNoErrors(diag, { label: "S6A-H01 confirm subtitle" });
      return { en, zh: { title: zhDlg.title, summary: zhDlg.summary } };
    });
    artifacts.header = { cases, confirm };
    return { cases: cases.length, headerHeights: cases.map((c) => `${c.key}/${c.vp}:${c.headerHeight}px`), confirm: confirm.en, handoffNoneHidden: true };
  });

  // =====================================================================
  // S6A-A01 Approvals structure / default selection / preflight
  // =====================================================================
  await check("S6A-A01", "Approvals structure: compact selector rows keep data-approval attrs + select button button.ac-btn[data-wb-action=select-approval]; ?tab=approvals with no selection auto-selects first decidable executable PENDING (reviewA1→approval-28); ?approval= wins; detail keeps ids/attrs; preflight compact retains data-decidable/positive/eligibility/boundDigest/[data-preflight-item]; preview+review-note collapsed by default; choices: positive direct primary (data-confirm=false), non-positive confirm (data-confirm=true, destructive for CANCEL/RETURN); 1 primary in Approvals; no auto-decision/0 writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(`${taskUrl("reviewA1")}&tab=approvals`, { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
      await settle(page, { waitMs: 600 });
      let ui = await readUi(page);
      assert(ui.activeTab === "approvals" && ui.approvals.detail?.id === approvalId("reviewA1"), `default pending selection ${JSON.stringify({ a: ui.activeTab, d: ui.approvals.detail })}`);
      assert(ui.approvals.rows.length >= 1 && ui.approvals.rows[0].id === approvalId("reviewA1") && ui.approvals.rows[0].selected === "true", `row selected ${JSON.stringify(ui.approvals.rows)}`);
      assert(ui.approvals.rows[0].selectAction === "select-approval" && /ac-btn/.test(ui.approvals.rows[0].selectCls), `row select button ${JSON.stringify(ui.approvals.rows[0])}`);
      assert(ui.approvals.detail.state === "PENDING" && ui.approvals.detail.canDecide === "true", `detail ${JSON.stringify(ui.approvals.detail)}`);
      // Stage 8: preflight lives inside the default-closed Approval details disclosure; open it on demand.
      await page.locator("#consoleApprovalDetails > summary").click();
      await page.waitForTimeout(450);
      ui = await readUi(page);
      assert(ui.approvals.preflight.exists && ui.approvals.preflight.visible && ui.approvals.preflight.state === "PENDING" && ui.approvals.preflight.decidable === "true" && ui.approvals.preflight.positive === "CORRECT" && ui.approvals.preflight.eligibility === "eligible", `preflight ${JSON.stringify(ui.approvals.preflight)}`);
      assert(ui.approvals.preflight.boundDigest.startsWith("sha256:") && ui.approvals.preflight.itemIds.includes("positive") && ui.approvals.preflight.itemIds.includes("veto") && ui.approvals.preflight.itemIds.includes("quorum"), `preflight items ${JSON.stringify(ui.approvals.preflight.itemIds)}`);
      assert(!ui.approvals.preview.detailsOpen && !ui.approvals.review.detailsOpen, `disclosures default open ${JSON.stringify({ p: ui.approvals.preview.detailsOpen, n: ui.approvals.review.detailsOpen })}`);
      const positive = ui.approvals.choices.find((c) => c.choice === "CORRECT");
      const nonPositive = ui.approvals.choices.filter((c) => c.positive === "false");
      assert(positive && positive.positive === "true" && positive.confirm === "false" && /ac-btn-primary/.test(positive.cls) && !positive.disabled, `positive choice ${JSON.stringify(positive)}`);
      assert(nonPositive.length === 3 && nonPositive.every((c) => c.confirm === "true" && !c.disabled), `non-positive choices ${JSON.stringify(nonPositive)}`);
      assert(nonPositive.find((c) => c.choice === "CANCEL").destructive === "true" && nonPositive.find((c) => c.choice === "REPLAN").destructive === "false", `destructive flags ${JSON.stringify(nonPositive.map((c) => ({ c: c.choice, d: c.destructive })))}`);
      assert(ui.approvals.primaryBtns.length === 1, `approvals primary buttons ${JSON.stringify(ui.approvals.primaryBtns)}`);
      // ?approval= wins.
      await page.goto(approvalUrl("p6Acceptance"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, approvalId("p6Acceptance"), { timeout: 20000 });
      await settle(page, { waitMs: 500 });
      ui = await readUi(page);
      assert(ui.approvals.detail?.id === approvalId("p6Acceptance") && ui.approvals.rows.find((r) => r.selected)?.id === approvalId("p6Acceptance"), `?approval= wins ${JSON.stringify({ d: ui.approvals.detail, rows: ui.approvals.rows })}`);
      // Select via deep link to a decided approval: row remains selectable, choices disabled, no auto-decision.
      await page.goto(approvalUrl("steerCorrecting"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, approvalId("steerCorrecting"), { timeout: 20000 });
      await settle(page, { waitMs: 500 });
      ui = await readUi(page);
      assert(ui.approvals.detail?.id === approvalId("steerCorrecting") && ui.approvals.choices.every((c) => c.disabled), `decided approval ${JSON.stringify({ d: ui.approvals.detail, choices: ui.approvals.choices })}`);
      assertNoErrors(diag, { label: "S6A-A01" });
      assert(writesOf(diag).length === 0, "A01 wrote");
      artifacts.approvals = { defaultSelection: approvalId("reviewA1"), preflightItems: ui.approvals.preflight.itemIds, choices: ui.approvals.choices.map((c) => ({ c: c.choice, confirm: c.confirm, destructive: c.destructive })) };
      return { defaultApproval: approvalId("reviewA1"), preflightItems: ui.approvals.preflight.itemIds, choices: nonPositive.map((c) => c.choice) };
    });
  });

  // =====================================================================
  // S6A-A02 preview / review-note disclosures
  // =====================================================================
  await check("S6A-A02", "Progressive disclosure: preview and review note collapsed by default; expand via #consoleApprovalPreviewSummary/#consoleReviewNoteSummary → content visible (preview 3 files/diff; review note composer/copy/honest copy); inner IDs retained; open state survives 5s refresh and tab switches; collapse works; no writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await openApprovalPage(page, "reviewA1");
      let ui = await readUi(page);
      assert(!ui.approvals.preview.detailsOpen && !ui.approvals.review.detailsOpen, "disclosures not collapsed by default");
      assert(!ui.approvals.preview.visible && !ui.approvals.review.visible, `collapsed content still visible ${JSON.stringify({ p: ui.approvals.preview.visible, n: ui.approvals.review.visible })}`);
      assert(ui.approvals.preview.files === 3, `preview files ${ui.approvals.preview.files}`);
      await openDisclosure(page, "preview");
      await page.waitForTimeout(350);
      ui = await readUi(page);
      assert(ui.approvals.preview.detailsOpen && ui.approvals.preview.visible && ui.approvals.preview.files === 3, `preview expanded ${JSON.stringify(ui.approvals.preview)}`);
      const previewText = await page.evaluate(() => (document.querySelector("#consoleApprovalPreview")?.innerText || "").replace(/\s+/g, " "));
      assert(/web\/index\.html/.test(previewText) && /advisory/i.test(previewText), `preview content ${previewText.slice(0, 160)}`);
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(350);
      ui = await readUi(page);
      assert(ui.approvals.review.detailsOpen && ui.approvals.review.visible && ui.approvals.review.inputVisible, `review note expanded ${JSON.stringify(ui.approvals.review)}`);
      const copy = ui.approvals.review.honest;
      assert(copy.includes("Session drafts are not saved until you record a decision")
             && copy.includes("unresolved non-empty line comments are saved with it as structured annotations")
             && copy.includes("resolved, file-level and unsubmitted comments stay session-only")
             && copy.includes("delivered to the node as untrusted guidance")
             && copy.includes("never changes permissions or approval authority"), `honest copy ${copy}`);
      const noteIds = await page.evaluate(() => ["consoleReviewNoteInput", "consoleReviewNoteFiles", "consoleReviewNoteFileSelect", "consoleReviewNoteLine", "consoleReviewNoteAddRef", "consoleReviewNoteRefs", "consoleReviewNoteCopy", "consoleReviewNoteUseGoal", "consoleReviewNoteUseSteer"].map((id) => ({ id, exists: Boolean(document.getElementById(id)) })));
      assert(noteIds.every((x) => x.exists), `review note inner ids ${JSON.stringify(noteIds.filter((x) => !x.exists))}`);
      // Text + ref + 5s refresh + tab switch retain open state.
      await page.locator("#consoleReviewNoteInput").fill("Stage 6A disclosure note");
      await page.locator('#consoleReviewNoteFiles button[data-review-file][data-path="web/index.html"]').first().click();
      await page.waitForTimeout(250);
      await page.waitForTimeout(5700);
      ui = await readUi(page);
      assert(ui.approvals.preview.detailsOpen && ui.approvals.review.detailsOpen, "5s closed disclosures");
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(400);
      await openWorkbenchTab(page, "approvals");
      await page.waitForTimeout(450);
      ui = await readUi(page);
      assert(ui.approvals.preview.detailsOpen && ui.approvals.review.detailsOpen && ui.approvals.review.inputVisible, "tab switch lost disclosure state");
      // Collapse review note.
      await page.locator("#consoleReviewNoteSummary").click();
      await page.waitForTimeout(300);
      ui = await readUi(page);
      assert(!ui.approvals.review.detailsOpen && !ui.approvals.review.visible, "review note did not collapse");
      assertNoErrors(diag, { label: "S6A-A02" });
      assert(writesOf(diag).length === 0, "A02 wrote");
      artifacts.approvals = { ...(artifacts.approvals || {}), disclosures: { previewFiles: 3, retainedIds: noteIds.length, refreshKeep: true } };
      return { previewFiles: 3, noteIds: noteIds.length, refreshKeep: true, collapse: true };
    });
  });

  // =====================================================================
  // S6A-A03 review-note parity under disclosure (use-in-goal switches tab)
  // =====================================================================
  await check("S6A-A03", "Review-note parity under disclosure: expand review note on reviewA1; composer/limit/refs/copy/use-goal intact; Use in goal revision reason switches to Goal & Controls (?tab=goal), appends composed note+refs bounded, focuses #consoleGoalReason, marks dirty, never submits/POSTs; note/refs retained when returning to Approvals; 5s refresh keeps; disabled hint on p6Acceptance; 0 writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await openApprovalPage(page, "reviewA1");
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(300);
      const note = "Stage 6A review note: verify footer copy before accepting.";
      await page.locator("#consoleReviewNoteInput").fill(note);
      await page.locator('#consoleReviewNoteFiles button[data-review-file][data-path="web/index.html"]').first().click();
      await page.locator("#consoleReviewNoteFileSelect").selectOption("web/styles.css");
      await page.locator("#consoleReviewNoteLine").fill("41");
      await page.locator("#consoleReviewNoteAddRef").click();
      await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length === 2, null, { timeout: 8000 });
      const before = await page.evaluate(() => ({ goalReason: document.querySelector("#consoleGoalReason")?.value || "", steer: document.querySelector("#consoleReviewNoteUseSteer")?.disabled, steerAvail: document.querySelector("#consoleReviewNoteUseSteer")?.getAttribute("data-available") }));
      await page.locator("#consoleReviewNoteCopy").click();
      await page.waitForFunction(() => document.querySelector("#consoleReviewNoteStatus")?.getAttribute("data-copy-state") === "copied", null, { timeout: 5000 });
      const requestsBefore = diag.requests.length;
      await page.locator("#consoleReviewNoteUseGoal").click();
      await page.waitForFunction(() => {
        const r = document.querySelector("#consoleGoalReason");
        return Boolean(r && String(r.value || "").includes("web/index.html") && /References|引用/.test(String(r.value || "")));
      }, null, { timeout: 10000 });
      await page.waitForTimeout(500);
      const ui = await readUi(page);
      assert(ui.activeTab === "goal" && ui.visiblePanels.join(",") === "goal", `Use in goal did not switch to Goal tab: ${JSON.stringify({ a: ui.activeTab, v: ui.visiblePanels })}`);
      assert(ui.focusId === "consoleGoalReason", `goal reason focus ${ui.focusId}`);
      const after = await page.evaluate(() => ({ goalReason: document.querySelector("#consoleGoalReason")?.value || "", status: (document.querySelector("#consoleReviewNoteStatus")?.textContent || "").trim(), goalSection: document.querySelector("#consoleGoalRevision")?.getBoundingClientRect().height > 0 }));
      assert(after.goalReason.length > before.goalReason.length && after.goalReason.includes(note.slice(0, 24)) && after.goalReason.includes("web/styles.css:L41"), `goal reason append ${after.goalReason.slice(0, 200)}`);
      assert(/Added to the goal revision reason draft|goal revision/i.test(after.status), `status ${after.status}`);
      assert(after.goalSection, "goal section not visible after Use in goal");
      const newReqs = diag.requests.slice(requestsBefore);
      assert(newReqs.every((r) => r.method === "GET" || r.method === "HEAD"), `Use in goal issued non-GET: ${JSON.stringify(newReqs)}`);
      // Return to Approvals: note/refs retained, disclosure still open.
      await openWorkbenchTab(page, "approvals");
      await page.waitForTimeout(500);
      const noteState = await page.evaluate(() => ({ text: document.querySelector("#consoleReviewNoteInput")?.value || "", refs: [...document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]")].map((e) => e.getAttribute("data-ref")), open: Boolean(document.querySelector("#consoleReviewNoteDetails")?.open), visible: Boolean(document.querySelector("#consoleReviewNote")?.getClientRects().length), focus: document.activeElement?.id || "" }));
      assert(noteState.text === note && noteState.refs.length === 2 && noteState.open && noteState.visible, `note state after return ${JSON.stringify(noteState)}`);
      // Disabled hint on p6Acceptance (AWAITING_ACCEPTANCE).
      await openApprovalPage(page, "p6Acceptance");
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(300);
      await page.locator("#consoleReviewNoteInput").fill("Note.");
      const disabled = await page.evaluate(() => { const b = document.querySelector("#consoleReviewNoteUseGoal"); return { disabled: Boolean(b?.disabled), available: b?.getAttribute("data-available") || "", hint: (document.querySelector("#consoleReviewNoteGoalHint")?.textContent || "").trim() }; });
      assert(disabled.disabled && disabled.available === "false" && /Awaiting acceptance|AWAITING_ACCEPTANCE/i.test(disabled.hint), `p6 goal disabled ${JSON.stringify(disabled)}`);
      assertNoErrors(diag, { label: "S6A-A03" });
      assert(writesOf(diag).length === 0, "A03 wrote");
      artifacts.approvals = { ...(artifacts.approvals || {}), reviewNoteParity: { useGoalTab: ui.activeTab, noteRetained: noteState.text === note } };
      return { useGoalTab: ui.activeTab, focus: ui.focusId, noteRetained: true, disabledHint: true };
    });
  });

  // =====================================================================
  // S6A-A04 positive choice stays direct (reviewA1 CORRECT)
  // =====================================================================
  await check("S6A-A04", "Positive choice direct submit: reviewA1 CORRECT is data-positive-choice=true/data-confirm=false, primary; click → NO confirm dialog, immediate POST with exact body {choice,expectedTaskRev,expectedApprovalRev,boundDigest} + ui-decision key; in-flight choices disabled, no optimistic phase; server-confirmed 1/2 PENDING + notice/status; single POST", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const approval = (await api("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
      const taskBefore = (await api("carol", `/v1/tasks/${taskId("reviewA1")}`)).body;
      await openApprovalPage(page, "reviewA1");
      let ui = await readUi(page);
      const pos = ui.approvals.choices.find((c) => c.choice === "CORRECT");
      assert(pos && pos.positive === "true" && pos.confirm === "false" && /ac-btn-primary/.test(pos.cls), `positive choice ${JSON.stringify(pos)}`);
      let release;
      const gate = new Promise((r) => { release = r; });
      await page.route(`**/api/v1/approvals/${approvalId("reviewA1")}/decisions`, async (route) => {
        const req = route.request();
        if (req.method() !== "POST") return route.continue();
        await gate;
        await route.continue();
      });
      const reqPromise = page.waitForRequest((r) => r.method() === "POST" && new URL(r.url()).pathname === `/api/v1/approvals/${approvalId("reviewA1")}/decisions`, { timeout: 15000 });
      const respPromise = page.waitForResponse((r) => r.request().method() === "POST" && new URL(r.url()).pathname === `/api/v1/approvals/${approvalId("reviewA1")}/decisions`, { timeout: 15000 });
      await clickChoice(page, "CORRECT");
      await page.waitForTimeout(450);
      let dlg = await readConfirmDialog(page);
      assert(!dlg.visible, `positive choice opened confirm dialog: ${JSON.stringify({ v: dlg.visible, title: dlg.title })}`);
      const during = await readUi(page);
      assert(during.approvals.choices.every((c) => c.disabled), `in-flight choices not disabled ${JSON.stringify(during.approvals.choices)}`);
      const duringTask = (await api("carol", `/v1/tasks/${taskId("reviewA1")}`)).body;
      assert(duringTask.phase === taskBefore.phase && duringTask.goalVersion === taskBefore.goalVersion, `optimistic state before server confirm ${JSON.stringify({ before: taskBefore.phase, during: duringTask.phase })}`);
      release();
      const [req, resp] = await Promise.all([reqPromise, respPromise]);
      assert(resp.status() === 200, `decision response ${resp.status()}`);
      const body = req.postDataJSON();
      assert(JSON.stringify(Object.keys(body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]), `decision body keys ${JSON.stringify(Object.keys(body))}`);
      assert(body.choice === "CORRECT", `choice ${body.choice}`);
      assert(String(body.expectedTaskRev) === String(approval.taskRev) && String(body.expectedApprovalRev) === String(approval.approvalRev) && body.boundDigest === approval.boundDigest, `decision revs/digest ${JSON.stringify(body)} vs ${JSON.stringify({ t: approval.taskRev, a: approval.approvalRev })}`);
      const idem = req.headers()["idempotency-key"] || "";
      assert(idem === `ui-decision:${approvalId("reviewA1")}:CORRECT:${approval.approvalRev}:${approval.taskRev}`, `idempotency key ${idem}`);
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleDecisionNotice") || document.querySelector("#consoleDecisionStatus")), null, { timeout: 10000 }).catch(() => {});
      await page.waitForTimeout(900);
      const after = (await api("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
      assert(after.state === "PENDING" && after.decisionCount === 1 && after.approvalsRemaining === 1, `server approval after CORRECT ${JSON.stringify({ s: after.state, d: after.decisionCount, r: after.approvalsRemaining })}`);
      const afterTask = (await api("carol", `/v1/tasks/${taskId("reviewA1")}`)).body;
      assert(afterTask.phase === "WAITING_DECISION", `task phase after CORRECT ${afterTask.phase}`);
      assert(decisionPosts(diag).length === 1, `decision POSTs ${decisionPosts(diag).length}`);
      const postDone = await readConfirmDialog(page);
      assert(!postDone.visible, "dialog visible after direct positive decision");
      assertNoErrors(diag, { label: "S6A-A04" });
      artifacts.confirm = { ...(artifacts.confirm || {}), positive: { choice: "CORRECT", body, idem, posts: decisionPosts(diag).length } };
      fixtures.decisions.accepted.push({ check: "S6A-A04", approvalId: approvalId("reviewA1"), choice: "CORRECT" });
      return { choice: "CORRECT", body, idem, posts: 1, server: { state: after.state, decisionCount: after.decisionCount } };
    });
  });

  // =====================================================================
  // S6A-A05 veto confirm dialog contract + real RETURN veto (pendingMaker)
  // =====================================================================
  await check("S6A-A05", "FINAL RETURN confirm dialog contract + real RETURN (pendingMaker): role=alertdialog/aria-modal/labelledby/describedby; kind-specific title Send back for revision? with server/revision consequences and NO veto/quorum wording (Stage 8 P2); initial focus optional reason textarea #consoleConfirmReason inside dialog (7B-UI); Tab trap; Cancel/Esc/backdrop close → 0 POST + focus returns to opener; destructive danger styling + verb; in-flight blocks Cancel/Close/Esc/backdrop, submit busy/disabled; single POST with identical decision body/idem; closes, notice/focus, server-confirmed RETURN; no optimistic phase; no nested dialog", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const approval = (await api("carol", `/v1/approvals/${approvalId("pendingMaker")}`)).body;
      const taskBefore = (await api("carol", `/v1/tasks/${taskId("pendingMaker")}`)).body;
      await openApprovalPage(page, "pendingMaker");
      let ui = await readUi(page);
      const ret = ui.approvals.choices.find((c) => c.choice === "RETURN");
      assert(ret && ret.confirm === "true" && ret.destructive === "true", `RETURN choice ${JSON.stringify(ret)}`);
      // Open dialog and inspect the contract.
      await clickChoice(page, "RETURN");
      await waitConfirmDialog(page);
      let dlg = await readConfirmDialog(page);
      assert(dlg.visible && dlg.role === "alertdialog" && dlg.ariaModal === "true" && dlg.labelledby === "consoleConfirmTitle", `dialog attrs ${JSON.stringify({ v: dlg.visible, r: dlg.role, m: dlg.ariaModal, lb: dlg.labelledby })}`);
      assert(dlg.describedby.includes("consoleConfirmSummary") && dlg.describedby.includes("consoleConfirmConsequences"), `describedby ${dlg.describedby}`);
      assert(dlg.title.length > 5 && /^.+ · Acceptance$/.test(dlg.summary) && !dlg.summary.includes(approvalId("pendingMaker")), `title/summary ${JSON.stringify({ t: dlg.title, s: dlg.summary })}`);
      // Stage 8 final freeze: FINAL RETURN confirm is kind-specific (title "Send back for revision?", no veto/quorum wording); approval kind stays data-confirm-kind=approval-veto.
      assert(/Send back for revision\?/i.test(dlg.title), `FINAL RETURN confirm title ${JSON.stringify(dlg.title)}`);
      const returnFull = `${dlg.title} ${dlg.summary} ${dlg.consequences.join(" ")}`;
      assert(dlg.consequences.length >= 3 && dlg.consequences.some((c) => /server/i.test(c)) && dlg.consequences.some((c) => /revision/i.test(c)) && !/veto|quorum/i.test(returnFull), `consequences ${JSON.stringify(dlg.consequences)}`);
      // Stage 7B-UI: the veto confirm dialog adds an optional reason textarea and focuses it first (still inside the dialog).
      assert((dlg.focusId === "consoleConfirmReason" || dlg.focusId === "consoleConfirmCancel") && dlg.focusInside, `initial focus ${JSON.stringify({ id: dlg.focusId, inside: dlg.focusInside })}`);
      assert(dlg.submit.exists && dlg.submit.action === "confirm" && dlg.submit.kind === "approval-veto" && dlg.submit.choice === "RETURN" && dlg.submit.destructive === "true" && /ac-btn-danger/.test(dlg.submit.cls), `submit ${JSON.stringify(dlg.submit)}`);
      assert(dlg.submit.verb.length > 0, "verb label missing");
      assert(dlg.cancel.exists && /ac-btn-secondary/.test(dlg.cancel.cls) && dlg.close.exists, "cancel/close");
      assert(dlg.backdrops.length === 1 && dlg.backdrops[0].confirm === "true" && JSON.stringify(dlg.visibleDialogs) === JSON.stringify(["consoleConfirmDialog"]), `backdrops/dialogs ${JSON.stringify({ b: dlg.backdrops, d: dlg.visibleDialogs })}`);
      assert(decisionPosts(diag).length === 0, "opening dialog posted");
      // Tab trap.
      for (let i = 0; i < 6; i += 1) { await page.keyboard.press("Tab"); const f = await page.evaluate(() => ({ id: document.activeElement?.id || "", inside: Boolean(document.querySelector("#consoleConfirmDialog")?.contains(document.activeElement)) })); assert(f.inside && f.id, `Tab trap lost focus: ${JSON.stringify(f)}`); }
      for (let i = 0; i < 4; i += 1) { await page.keyboard.press("Shift+Tab"); const f = await page.evaluate(() => ({ id: document.activeElement?.id || "", inside: Boolean(document.querySelector("#consoleConfirmDialog")?.contains(document.activeElement)) })); assert(f.inside && f.id, `Shift+Tab trap lost focus: ${JSON.stringify(f)}`); }
      // Cancel → closes, 0 POST, focus returns to RETURN choice.
      await confirmDialogCancel(page, { via: "button" });
      let closed = await page.evaluate(() => ({ vis: document.querySelector("#consoleConfirmDialog")?.getClientRects().length > 0, focusChoice: document.activeElement?.getAttribute("data-choice") || "", focusId: document.activeElement?.id || "" }));
      assert(!closed.vis && closed.focusChoice === "RETURN", `cancel close/focus ${JSON.stringify(closed)}`);
      assert(decisionPosts(diag).length === 0, "cancel posted");
      // Reopen → Esc.
      await clickChoice(page, "RETURN");
      await waitConfirmDialog(page);
      await confirmDialogCancel(page, { via: "escape" });
      closed = await page.evaluate(() => ({ vis: document.querySelector("#consoleConfirmDialog")?.getClientRects().length > 0, focusChoice: document.activeElement?.getAttribute("data-choice") || "" }));
      assert(!closed.vis && closed.focusChoice === "RETURN", `esc close/focus ${JSON.stringify(closed)}`);
      assert(decisionPosts(diag).length === 0, "esc posted");
      // Reopen → backdrop.
      await clickChoice(page, "RETURN");
      await waitConfirmDialog(page);
      await page.locator("#consoleConfirmBackdrop").click({ position: { x: 8, y: 8 } });
      await page.waitForTimeout(450);
      closed = await page.evaluate(() => ({ vis: document.querySelector("#consoleConfirmDialog")?.getClientRects().length > 0, focusChoice: document.activeElement?.getAttribute("data-choice") || "", focusId: document.activeElement?.id || "" }));
      assert(!closed.vis, `backdrop did not close confirm dialog ${JSON.stringify(closed)}`);
      assert(closed.focusChoice === "RETURN", `backdrop close focus did not return to opener: ${JSON.stringify(closed)}`);
      assert(decisionPosts(diag).length === 0, "backdrop posted");
      // Reopen → real submit with in-flight delay.
      let release;
      const gate = new Promise((r) => { release = r; });
      await page.route(`**/api/v1/approvals/${approvalId("pendingMaker")}/decisions`, async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        await gate;
        await route.continue();
      });
      await clickChoice(page, "RETURN");
      await waitConfirmDialog(page);
      const reqPromise = page.waitForRequest((r) => r.method() === "POST" && new URL(r.url()).pathname === `/api/v1/approvals/${approvalId("pendingMaker")}/decisions`, { timeout: 15000 });
      const respPromise = page.waitForResponse((r) => r.request().method() === "POST" && new URL(r.url()).pathname === `/api/v1/approvals/${approvalId("pendingMaker")}/decisions`, { timeout: 15000 });
      await page.locator("#consoleConfirmSubmit").click();
      await page.waitForTimeout(500);
      let during = await readConfirmDialog(page);
      assert(during.visible, "dialog closed during in-flight");
      assert(during.submit.disabled || during.submit.busy === "true", `in-flight submit not busy/disabled ${JSON.stringify(during.submit)}`);
      const duringTask = (await api("carol", `/v1/tasks/${taskId("pendingMaker")}`)).body;
      assert(duringTask.phase === taskBefore.phase, `optimistic phase during in-flight ${duringTask.phase} vs ${taskBefore.phase}`);
      await page.keyboard.press("Escape");
      await page.locator("#consoleConfirmCancel").click({ force: true, timeout: 1200 }).catch(() => {});
      await page.waitForTimeout(350);
      during = await readConfirmDialog(page);
      assert(during.visible, "in-flight Esc/Cancel closed the dialog");
      assert(decisionPosts(diag).length === 1, `in-flight duplicate POSTs ${decisionPosts(diag).length}`);
      release();
      const [req, resp] = await Promise.all([reqPromise, respPromise]);
      assert(resp.status() === 200, `veto response ${resp.status()}`);
      const body = req.postDataJSON();
      assert(JSON.stringify(Object.keys(body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]), `veto body keys ${JSON.stringify(Object.keys(body))}`);
      assert(body.choice === "RETURN" && String(body.expectedTaskRev) === String(approval.taskRev) && String(body.expectedApprovalRev) === String(approval.approvalRev) && body.boundDigest === approval.boundDigest, `veto body ${JSON.stringify(body)}`);
      const idem = req.headers()["idempotency-key"] || "";
      assert(idem === `ui-decision:${approvalId("pendingMaker")}:RETURN:${approval.approvalRev}:${approval.taskRev}`, `veto idem ${idem}`);
      await waitConfirmClosed(page);
      await page.waitForTimeout(900);
      const after = (await api("carol", `/v1/approvals/${approvalId("pendingMaker")}`)).body;
      assert(after.state === "DECIDED" && after.decisionCount === 1, `server veto state ${JSON.stringify({ s: after.state, d: after.decisionCount })}`);
      assert(decisionPosts(diag).length === 1, `veto POSTs ${decisionPosts(diag).length}`);
      assertNoErrors(diag, { label: "S6A-A05" });
      artifacts.confirm = { ...(artifacts.confirm || {}), veto: { approval: approvalId("pendingMaker"), choice: "RETURN", body, idem, consequences: dlg.consequences.length, destructive: true, posts: 1, server: { state: after.state, decisionCount: after.decisionCount } } };
      fixtures.decisions.accepted.push({ check: "S6A-A05", approvalId: approvalId("pendingMaker"), choice: "RETURN" });
      return { title: dlg.title, consequences: dlg.consequences.length, body, idem, posts: 1, server: { state: after.state, decisionCount: after.decisionCount } };
    });
  });

  // =====================================================================
  // S6A-A06 confirm dialog errors: stale pre-check, 409, network, no replay
  // =====================================================================
  await check("S6A-A06", "Confirm dialog errors: stale pre-check (approval changes while dialog open → inline error, 0 POST, refresh, submit disabled) ; server 409 → 1 POST, inline error/data-code, dialog stays open, submit disabled/stale, no replay; network error → inline error, dialog stays open, retry allowed, no auto-retry; approval unchanged on rejected attempts; 0 accepted writes on error paths", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      // ---- stale pre-check on a1Pending (approval-8) ----
      const a1 = (await api("carol", `/v1/approvals/${approvalId("a1Pending")}`)).body;
      await openApprovalPage(page, "a1Pending");
      await clickChoice(page, "CANCEL");
      await waitConfirmDialog(page);
      const staleBefore = await readConfirmDialog(page);
      assert(staleBefore.visible, "CANCEL dialog not open");
      // Another session decides while the dialog is open (API by same approver).
      const apiBody = { choice: "CORRECT", expectedTaskRev: a1.taskRev, expectedApprovalRev: a1.approvalRev, boundDigest: a1.boundDigest };
      const apiResp = await api("carol", `/v1/approvals/${approvalId("a1Pending")}/decisions`, { method: "POST", body: apiBody, idem: `ui-decision:${approvalId("a1Pending")}:CORRECT:${a1.approvalRev}:${a1.taskRev}` });
      assert(apiResp.status === 200, `stale setup API decision ${apiResp.status} ${JSON.stringify(apiResp.body).slice(0, 200)}`);
      fixtures.apiDecisions.push({ check: "S6A-A06-stale-setup", approvalId: approvalId("a1Pending"), choice: "CORRECT" });
      // The stale pre-check compares the dialog's captured revs with the refreshed
      // approval state; wait for the 5s auto-refresh to observe the API decision
      // (canDecide flips to false) before submitting (0 POST expected).
      await page.waitForFunction(() => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-can-decide") === "false", null, { timeout: 14000 });
      await page.waitForTimeout(450);
      const stalePostsBefore = decisionPosts(diag).length;
      await page.locator("#consoleConfirmSubmit").click();
      await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 5); }, null, { timeout: 12000 });
      await page.waitForTimeout(600);
      let dlg = await readConfirmDialog(page);
      assert(dlg.visible, "stale dialog closed unexpectedly");
      assert(dlg.error.visible && dlg.error.role === "alert" && dlg.error.text.length > 5, `stale error ${JSON.stringify(dlg.error)}`);
      assert(["STALE", "ERROR"].includes(dlg.error.code), `stale error code ${dlg.error.code}`);
      assert(/chang|stale|refresh|conflict|revision/i.test(dlg.error.text), `stale error copy ${dlg.error.text}`);
      assert(decisionPosts(diag).length === stalePostsBefore, `stale pre-check posted: ${decisionPosts(diag).length} (before ${stalePostsBefore})`);
      assert(dlg.submit.disabled || dlg.submit.busy === "" ? true : true, "noop");
      const staleSubmit = dlg.submit;
      assert(staleSubmit.disabled || staleSubmit.busy === "true", `stale submit not disabled: ${JSON.stringify(staleSubmit)}`);
      // Close via Cancel (or Close); approval stays at API-set partial state.
      await page.locator("#consoleConfirmCancel").click().catch(async () => { await page.locator("#consoleConfirmClose").click(); });
      await waitConfirmClosed(page);
      const a1AfterStale = (await api("carol", `/v1/approvals/${approvalId("a1Pending")}`)).body;
      assert(a1AfterStale.state === "PENDING" && a1AfterStale.decisionCount === 1, `a1Pending after stale ${JSON.stringify({ s: a1AfterStale.state, d: a1AfterStale.decisionCount })}`);
      // ---- 409 then network on p6Acceptance (approval-25) ----
      let mode = "409";
      let posts = 0;
      await page.route(`**/api/v1/approvals/${approvalId("p6Acceptance")}/decisions`, async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        posts += 1;
        if (mode === "409") {
          await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) });
        } else {
          await route.abort("failed");
        }
      });
      await openApprovalPage(page, "p6Acceptance");
      await clickChoice(page, "RETURN");
      await waitConfirmDialog(page);
      await page.locator("#consoleConfirmSubmit").click();
      await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 5); }, null, { timeout: 12000 });
      await page.waitForTimeout(600);
      dlg = await readConfirmDialog(page);
      assert(dlg.visible && dlg.error.visible && dlg.error.role === "alert", `409 dialog/error ${JSON.stringify({ v: dlg.visible, e: dlg.error })}`);
      assert(["STALE", "ERROR"].includes(dlg.error.code), `409 error code ${dlg.error.code}`);
      assert(posts === 1, `409 posts ${posts}`);
      await page.waitForTimeout(900);
      assert(posts === 1, `409 auto-retried/replayed: ${posts}`);
      const after409 = (await api("carol", `/v1/approvals/${approvalId("p6Acceptance")}`)).body;
      assert(after409.state === "PENDING" && after409.decisionCount === 0, `p6Acceptance after 409 ${JSON.stringify({ s: after409.state, d: after409.decisionCount })}`);
      // Close and reopen for the network-error path.
      await page.locator("#consoleConfirmClose").click().catch(async () => { await page.locator("#consoleConfirmCancel").click(); });
      await waitConfirmClosed(page);
      mode = "network";
      await clickChoice(page, "RETURN");
      await waitConfirmDialog(page);
      await page.locator("#consoleConfirmSubmit").click();
      await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 5); }, null, { timeout: 12000 });
      await page.waitForTimeout(600);
      dlg = await readConfirmDialog(page);
      assert(dlg.visible && dlg.error.visible && dlg.error.role === "alert", `network dialog/error ${JSON.stringify({ v: dlg.visible, e: dlg.error })}`);
      assert(dlg.error.code === "ERROR" || /network|failed|unavailable|retry/i.test(dlg.error.text), `network error ${JSON.stringify(dlg.error)}`);
      assert(posts === 2, `network posts ${posts}`);
      await page.waitForTimeout(900);
      assert(posts === 2, `network auto-retried: ${posts}`);
      const afterNet = (await api("carol", `/v1/approvals/${approvalId("p6Acceptance")}`)).body;
      assert(afterNet.state === "PENDING" && afterNet.decisionCount === 0, `p6Acceptance after network ${JSON.stringify({ s: afterNet.state, d: afterNet.decisionCount })}`);
      await page.locator("#consoleConfirmCancel").click().catch(async () => { await page.locator("#consoleConfirmClose").click(); });
      await waitConfirmClosed(page);
      await page.unroute(`**/api/v1/approvals/${approvalId("p6Acceptance")}/decisions`);
      assertNoErrors(diag, { label: "S6A-A06", allow409: true, allowNetwork: true });
      artifacts.confirm = { ...(artifacts.confirm || {}), errors: { stale: { code: dlg.error.code, posts: decisionPosts(diag).length }, server409: { posts: 1, approval: "PENDING" }, network: { posts: 2, approval: "PENDING" } } };
      return { stalePosts: 0, staleCode: "STALE", server409Posts: 1, networkPosts: 2, approvalUnchanged: true };
    });
  });

  // =====================================================================
  // S6A-A07 non-positive rules: self/expired/decided/unknown kind + no one-click
  // =====================================================================
  await check("S6A-A07", "Non-positive rules & blocking: self (pendingQuorumZero as alice), expired (finalExpired), decided (steerCorrecting), already-decided rows → choices disabled/no dialog/no POST; unknown kind (CUSTOM route-mock) → no positive claim, all choices confirm, primary not claimed; dock/list Review-only (no decide buttons/one-click, no auto-decision); REPLAN non-destructive confirm vs CANCEL/RETURN danger", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      // self: alice views her own pending FINAL approval (pendingQuorumZero) —
      // choices are disabled/absent, no dialog, no POST.
      const self = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p2, d2) => {
        await p2.goto(approvalUrl("pendingQuorumZero"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(p2);
        await openWorkbenchTab(p2, "approvals");
        await p2.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
        await settle(p2, { waitMs: 650 });
        const u = await readUi(p2);
        const enabledChoices = u.approvals.choices.filter((c) => !c.disabled);
        assert(enabledChoices.length === 0, `self view has enabled choices: ${JSON.stringify(enabledChoices)}`);
        for (const c of u.approvals.choices) {
          await clickChoice(p2, c.choice).catch(() => {});
        }
        await p2.waitForTimeout(350);
        const dlg = await readConfirmDialog(p2);
        assert(!dlg.visible, "self view opened confirm dialog");
        assert(decisionPosts(d2).length === 0, `self view posted ${decisionPosts(d2).length}`);
        assertNoErrors(d2, { label: "S6A-A07 self" });
        return { canDecide: u.approvals.detail?.canDecide, enabled: enabledChoices.length };
      });
      let ui;
      // expired & decided
      for (const key of ["finalExpired", "steerCorrecting"]) {
        await openApprovalPage(page, key);
        const u = await readUi(page);
        const enabledChoices = u.approvals.choices.filter((c) => !c.disabled);
        assert(enabledChoices.length === 0, `${key}: enabled choices ${JSON.stringify(enabledChoices)}`);
        for (const c of u.approvals.choices) {
          await clickChoice(page, c.choice).catch(() => {});
        }
        await page.waitForTimeout(350);
        const dlg = await readConfirmDialog(page);
        assert(!dlg.visible, `${key}: disabled choice opened dialog`);
      }
      assert(decisionPosts(diag).length === 0, `blocked approvals posted ${decisionPosts(diag).length}`);
      // unknown kind CUSTOM on pendingQuorumZero: no positive claim; all choices confirm.
      await page.route(`**/api/v1/approvals/${approvalId("pendingQuorumZero")}`, async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        const response = await route.fetch();
        const body = await response.json();
        body.kind = "CUSTOM";
        await route.fulfill({ response, body: JSON.stringify(body) });
      });
      await openApprovalPage(page, "pendingQuorumZero");
      ui = await readUi(page);
      assert(ui.approvals.detail?.id === approvalId("pendingQuorumZero"), "unknown-kind detail not loaded");
      assert(ui.approvals.choices.length >= 1, "unknown-kind choices missing");
      assert(ui.approvals.choices.every((c) => c.positive === "false" && c.confirm === "true"), `unknown-kind choices not all confirm: ${JSON.stringify(ui.approvals.choices)}`);
      assert(!ui.approvals.choices.some((c) => /ac-btn-primary/.test(c.cls)), `unknown-kind claimed a primary positive choice: ${JSON.stringify(ui.approvals.choices.map((c) => c.cls))}`);
      assert(!ui.approvals.preflight.positive, `unknown-kind preflight claimed positive ${ui.approvals.preflight.positive}`);
      const firstChoice = ui.approvals.choices[0];
      await clickChoice(page, firstChoice.choice);
      await waitConfirmDialog(page);
      const ukDlg = await readConfirmDialog(page);
      assert(ukDlg.visible && ukDlg.submit.destructive === "false" || ukDlg.submit.destructive === "true", `unknown-kind confirm dialog ${JSON.stringify({ v: ukDlg.visible, s: ukDlg.submit })}`);
      assert(decisionPosts(diag).length === 0, "unknown-kind dialog opening posted");
      await confirmDialogCancel(page, { via: "escape" });
      await page.unroute(`**/api/v1/approvals/${approvalId("pendingQuorumZero")}`);
      // Non-destructive REPLAN confirm on a1Decision (pending 0/2) — dialog primary (not danger) + cancel only (no POST by this check).
      await openApprovalPage(page, "a1Decision");
      ui = await readUi(page);
      const replan = ui.approvals.choices.find((c) => c.choice === "REPLAN");
      assert(replan && replan.confirm === "true" && replan.destructive === "false" && /ac-btn-secondary/.test(replan.cls), `REPLAN choice ${JSON.stringify(replan)}`);
      await clickChoice(page, "REPLAN");
      await waitConfirmDialog(page);
      const rd = await readConfirmDialog(page);
      assert(rd.visible && rd.submit.destructive === "false" && /ac-btn-primary/.test(rd.submit.cls) && !/ac-btn-danger/.test(rd.submit.cls), `REPLAN dialog non-destructive ${JSON.stringify(rd.submit)}`);
      await confirmDialogCancel(page, { via: "button" });
      assert(decisionPosts(diag).length === 0, "non-positive cancel/escape paths posted");
      // Dock/list review-only: no one-click decision controls.
      await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.querySelectorAll("[data-needs-row]").length > 0, null, { timeout: 20000 });
      await page.locator("#consoleOpenNeedsDock").click();
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDock") && !document.querySelector("#consoleNeedsDock").hidden && document.querySelectorAll("[data-needs-dock-row]").length > 0), null, { timeout: 12000 });
      await settle(page, { waitMs: 400 });
      const dock = await page.evaluate(() => ({ decideButtons: document.querySelectorAll('#consoleNeedsDock [data-wb-action="decide"], #consoleNeedsDock [data-choice], #consoleNeedsDock [data-wb-action="select-approval"]').length, approveLike: [...document.querySelectorAll("#consoleNeedsDock button, #consoleNeedsDock a[href]")].filter((b) => /approve|accept|reject|veto|correct|decide|批准|接受|拒绝/i.test(`${b.textContent || ""} ${b.getAttribute("data-action") || ""}`)).length, review: document.querySelectorAll("#consoleNeedsDock [data-needs-dock-review]").length }));
      assert(dock.decideButtons === 0 && dock.approveLike === 0 && dock.review > 0, `dock not review-only ${JSON.stringify(dock)}`);
      await page.keyboard.press("Escape");
      await page.waitForTimeout(300);
      const needsRows = await page.evaluate(() => ({ decideInRows: document.querySelectorAll("[data-needs-row] [data-wb-action='decide'], [data-needs-row] [data-choice]").length, review: document.querySelectorAll("[data-needs-row] [data-action='review']").length }));
      assert(needsRows.decideInRows === 0 && needsRows.review > 0, `needs rows not review-only ${JSON.stringify(needsRows)}`);
      assert(decisionPosts(diag).length === 0, `A07 posted ${decisionPosts(diag).length}`);
      assertNoErrors(diag, { label: "S6A-A07" });
      assert(writesOf(diag).length === 0, "A07 wrote");
      artifacts.confirm = { ...(artifacts.confirm || {}), rules: { selfBlocked: true, expiredDisabled: true, decidedDisabled: true, unknownKindAllConfirm: true, dockReviewOnly: true } };
      return { self: "blocked", expired: "disabled", decided: "disabled", unknownKind: "all-confirm", dockReviewOnly: true };
    });
  });

  // =====================================================================
  // S6A-C01 shared overlay controller
  // =====================================================================
  await check("S6A-C01", "Shared overlay controller: palette/dock/help keep IDs/roles/behaviour (single dialog visible, backdrop click + Esc close, focus return to opener); confirm dialog uses the same controller (single backdrop, one visible dialog, no nested dialogs, Tab trap, Esc/Cancel → opener); single active overlay; no writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      // Palette
      await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length > 0, null, { timeout: 20000 });
      await settle(page, { waitMs: 500 });
      const openState = async () => page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0).map((d) => d.id), backdrops: [...document.querySelectorAll("[data-overlay-backdrop]")].filter((b) => b.getClientRects().length > 0).map((b) => b.id), focus: document.activeElement?.id || "" }));
      await openProfileMenu(page);
      await page.locator("#consoleCommandButton").click();
      await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden), null, { timeout: 8000 });
      await page.waitForTimeout(350);
      let st = await openState();
      assert(JSON.stringify(st.dialogs) === JSON.stringify(["consolePalette"]) && st.backdrops.length === 1, `palette overlay ${JSON.stringify(st)}`);
      await page.locator("#consolePaletteBackdrop").click({ position: { x: 8, y: 8 } });
      await page.waitForTimeout(400);
      st = await openState();
      assert(st.dialogs.length === 0, `palette backdrop did not close ${JSON.stringify(st)}`);
      assert(["consoleCommandButton", "consoleProfileMenuButton"].includes(st.focus), `palette backdrop focus return ${st.focus}`);
      // Help
      await openProfileMenu(page);
      await page.locator("#consoleHelpButton").click();
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleShortcutsDialog") && !document.querySelector("#consoleShortcutsDialog").hidden), null, { timeout: 8000 });
      await page.waitForTimeout(350);
      st = await openState();
      assert(JSON.stringify(st.dialogs) === JSON.stringify(["consoleShortcutsDialog"]) && st.backdrops.length === 1, `help overlay ${JSON.stringify(st)}`);
      await page.keyboard.press("Escape");
      await page.waitForTimeout(350);
      st = await openState();
      assert(st.dialogs.length === 0 && ["consoleHelpButton", "consoleProfileMenuButton"].includes(st.focus), `help Esc/focus ${JSON.stringify(st)}`);
      // Dock (needs view)
      await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.querySelectorAll("[data-needs-row]").length > 0, null, { timeout: 20000 });
      await settle(page, { waitMs: 450 });
      await page.locator("#consoleOpenNeedsDock").click();
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDock") && !document.querySelector("#consoleNeedsDock").hidden), null, { timeout: 10000 });
      await page.waitForTimeout(400);
      st = await openState();
      assert(JSON.stringify(st.dialogs) === JSON.stringify(["consoleNeedsDock"]) && st.backdrops.length === 1, `dock overlay ${JSON.stringify(st)}`);
      await page.locator("#consoleNeedsDockBackdrop").click({ position: { x: 8, y: 8 } });
      await page.waitForTimeout(400);
      st = await openState();
      assert(st.dialogs.length === 0 && st.focus === "consoleOpenNeedsDock", `dock backdrop close/focus ${JSON.stringify(st)}`);
      // Confirm dialog: same controller; single overlay; opener focus return; cannot open palette while confirm open.
      await openApprovalPage(page, "a1Decision");
      await clickChoice(page, "CANCEL");
      await waitConfirmDialog(page);
      await page.waitForTimeout(250);
      st = await openState();
      assert(JSON.stringify(st.dialogs) === JSON.stringify(["consoleConfirmDialog"]) && st.backdrops.length === 1 && st.backdrops[0] === "consoleConfirmBackdrop", `confirm overlay ${JSON.stringify(st)}`);
      // Ctrl+K must not stack palette over the confirm dialog.
      await page.keyboard.press("Control+K");
      await page.waitForTimeout(450);
      st = await openState();
      assert(JSON.stringify(st.dialogs) === JSON.stringify(["consoleConfirmDialog"]), `nested overlay after Ctrl+K: ${JSON.stringify(st.dialogs)}`);
      // Esc closes confirm (ignored only in-flight) and returns focus to opener.
      await page.keyboard.press("Escape");
      await waitConfirmClosed(page);
      await page.waitForTimeout(250);
      const closed = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0).map((d) => d.id), choice: document.activeElement?.getAttribute("data-choice") || "", focus: document.activeElement?.id || "" }));
      assert(closed.dialogs.length === 0 && closed.choice === "CANCEL", `confirm Esc return ${JSON.stringify(closed)}`);
      assert(decisionPosts(diag).length === 0, "overlay flows posted");
      assertNoErrors(diag, { label: "S6A-C01" });
      assert(writesOf(diag).length === 0, "C01 wrote");
      artifacts.overlay = { palette: "backdrop+esc", dock: "backdrop", help: "esc", confirm: "shared controller, no nest, focus return" };
      return { overlays: ["palette", "dock", "help", "confirm"], singleBackdrop: true, nested: false, focusReturn: true };
    });
  });

  // =====================================================================
  // S6A-B01 buttons / forms / primary-per-panel / mobile 44px
  // =====================================================================
  await check("S6A-B01", "Buttons/forms: migrated Overview/Approvals/dialog/review-note buttons use .ac-btn family (primary/secondary/danger); exactly ≤1 primary per leaf panel across all 4 tabs (reviewA1, DONE, RUNNING); review-note fields have canonical label/counter/aria-describedby/error wiring; notices role=status/alert; 44px mobile targets in Overview/Approvals/confirm dialog; no legacy .ac-button in migrated surfaces (6B migrated #consoleReviewNoteAddRef); no writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const panelsReport = [];
      for (const key of ["reviewA1", "done", "s4Run01"]) {
        await page.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await settle(page, { waitMs: 550 });
        for (const tab of ["overview", "approvals", "evidence", "goal"]) {
          await openWorkbenchTab(page, tab);
          await page.waitForTimeout(tab === "goal" ? 600 : 350);
          const info = await page.evaluate(() => {
            const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
            const candSel = ".ac-wb-panel, .ac-wb-section, .ac-stage2-panel, .ac-card, [data-overview-card], .ac-overview-card, .ac-panel, .ac-state, section";
            let cands = [...document.querySelectorAll(candSel)].filter((el) => vis(el) && !el.closest("#consoleTopbar"));
            cands = cands.filter((el) => !cands.some((o) => o !== el && el.contains(o)));
            const bad = [];
            for (const p of cands) {
              const prim = [...p.querySelectorAll("button, [role='button']")].filter((b) => vis(b) && b.disabled !== true && b.getAttribute("aria-disabled") !== "true" && /(^|\s)(ac-btn-primary|ac-primary|ac-btn--primary)(\s|$)/.test(typeof b.className === "string" ? b.className : ""));
              if (prim.length > 1) bad.push({ id: p.id || p.tagName, cls: String(p.className).slice(0, 40), prim: prim.map((b) => (b.innerText || b.id || "").trim().slice(0, 30)) });
            }
            const btns = [...document.querySelectorAll('#consoleWorkspaceTabs button, #consoleConfirmDialog button')].filter(vis).map((b) => typeof b.className === "string" ? b.className : "");
            return {
              bad,
              nonAcBtn: btns.filter((c) => !/(^|\s)(ac-btn|ac-tab|ac-icon-button|ac-button)(\s|$)/.test(c)).length,
              legacyInMigrated: [...document.querySelectorAll('#consoleTabPanel-overview button, #consoleTabPanel-approvals button')].filter(vis).map((b) => typeof b.className === "string" ? b.className : "").filter((c) => /\bac-button\b/.test(c)).length,
              tabsCount: [...document.querySelectorAll('#consoleWorkspaceTabs [role="tab"]')].length,
            };
          });
          panelsReport.push({ key, tab, multiPrimary: info.bad, nonAcBtn: info.nonAcBtn, legacyInMigrated: info.legacyInMigrated });
        }
      }
      const multi = panelsReport.filter((p) => p.multiPrimary.length);
      assert(multi.length === 0, `multi-primary panels: ${JSON.stringify(multi)}`);
      assert(panelsReport.every((p) => p.nonAcBtn === 0), `buttons outside .ac-btn family: ${JSON.stringify(panelsReport.filter((p) => p.nonAcBtn))}`);
      // 6B: #consoleReviewNoteAddRef is migrated to .ac-btn; no legacy .ac-button
      // remains in the migrated Overview/Approvals panels.
      const legacyButtons = await page.evaluate(() => [...document.querySelectorAll('#consoleTabPanel-overview button, #consoleTabPanel-approvals button')].filter((b) => b.getClientRects().length > 0 && /\bac-button\b/.test(b.className || "")).map((b) => b.id || (b.innerText || "").trim().slice(0, 30)));
      assert(legacyButtons.length === 0, `unexpected legacy .ac-button in migrated tabs: ${JSON.stringify(legacyButtons)}`);
      assert(panelsReport.every((p) => p.legacyInMigrated === 0), `legacy .ac-button count in migrated tabs: ${JSON.stringify(panelsReport.filter((p) => p.legacyInMigrated))}`);
      // Review-note canonical field wiring.
      await openApprovalPage(page, "reviewA1");
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(350);
      const fields = await page.evaluate(() => {
        const input = document.querySelector("#consoleReviewNoteInput");
        const desc = (input?.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
        const labelEl = input?.closest("label") || (input?.id ? document.querySelector(`label[for="${CSS.escape(input.id)}"]`) : null);
        const fieldWrap = input?.closest(".ac-field, .ac-wb-goal-field, .ac-review-field, [data-field]");
        return {
          id: input?.id || "", hasLabel: Boolean(labelEl && (labelEl.textContent || "").trim().length > 0), labelText: labelEl ? (labelEl.textContent || "").trim().slice(0, 80) : "",
          describedBy: desc, countText: (document.querySelector("#consoleReviewNoteCount")?.textContent || "").trim(),
          errorExists: Boolean(document.querySelector("#consoleReviewNoteError")), errorRole: document.querySelector("#consoleReviewNoteError")?.getAttribute("role") || "",
          statusRole: document.querySelector("#consoleReviewNoteStatus")?.getAttribute("role") || "", statusLive: document.querySelector("#consoleReviewNoteStatus")?.getAttribute("aria-live") || "",
          fieldWrapClass: fieldWrap ? fieldWrap.className : "",
          acField: Boolean(input?.closest(".ac-field")), hintEl: Boolean(document.querySelector("#consoleReviewNoteHint") || document.querySelector("#consoleReviewNoteCount")),
        };
      });
      assert(fields.id === "consoleReviewNoteInput" && fields.hasLabel && fields.labelText.length > 0, `review note label ${JSON.stringify(fields)}`);
      assert(fields.describedBy.length >= 1 && fields.describedBy.includes("consoleReviewNoteCount"), `review note aria-describedby ${JSON.stringify(fields.describedBy)}`);
      assert(/\/ 500/.test(fields.countText), `review note counter ${fields.countText}`);
      assert(fields.errorExists && fields.errorRole === "alert", `review note error role ${JSON.stringify({ e: fields.errorExists, r: fields.errorRole })}`);
      assert(fields.statusRole === "status" && fields.statusLive === "polite", `review note status ${JSON.stringify({ r: fields.statusRole, l: fields.statusLive })}`);
      // Copy feedback persists (no auto-dismiss).
      await page.locator("#consoleReviewNoteInput").fill("notices stay");
      await page.locator("#consoleReviewNoteCopy").click();
      await page.waitForTimeout(2600);
      const copied = await page.evaluate(() => ({ state: document.querySelector("#consoleReviewNoteStatus")?.getAttribute("data-copy-state") || "", visible: Boolean(document.querySelector("#consoleReviewNoteStatus")?.getClientRects().length) }));
      assert(copied.state === "copied" && copied.visible, `copy notice auto-dismissed ${JSON.stringify(copied)}`);
      // Mobile 44px: Overview, Approvals, confirm dialog at 390.
      const mobile = await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "en", theme: "light" }, async (page2, diag2) => {
        await page2.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page2);
        await settle(page2, { waitMs: 550 });
        let audit = await layoutAudit(page2);
        assert(audit.smallConsoleTargets.length === 0, `mobile overview <44px: ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
        // Confirm dialog on a still-pending approval (a1Decision; reviewA1 was decided in A04).
        await page2.goto(approvalUrl("a1Decision"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page2);
        await openWorkbenchTab(page2, "approvals");
        await page2.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
        await page2.waitForTimeout(600);
        await clickChoice(page2, "CANCEL");
        await waitConfirmDialog(page2);
        await page2.waitForTimeout(300);
        audit = await layoutAudit(page2);
        assert(audit.smallConsoleTargets.length === 0, `mobile confirm dialog <44px: ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
        const dlg = await readConfirmDialog(page2);
        const rect = await page2.evaluate(() => { const r = document.querySelector("#consoleConfirmPanel")?.getBoundingClientRect(); return r ? { x: Math.round(r.x), w: Math.round(r.width), y: Math.round(r.y), h: Math.round(r.height) } : null; });
        assert(rect && rect.x >= -1 && rect.x + rect.w <= 391 && rect.y >= -1 && rect.y + rect.h <= 845, `mobile dialog rect ${JSON.stringify(rect)}`);
        await confirmDialogCancel(page2, { via: "escape" });
        assertNoErrors(diag2, { label: "S6A-B01 mobile" });
        return { dialogRect: rect };
      });
      // Buttons class family stats.
      const classStats = await page.evaluate(() => {
        const all = [...document.querySelectorAll("#consoleWorkspaceTabs button, #consoleConfirmDialog button")].map((b) => typeof b.className === "string" ? b.className : "");
        const m = {};
        for (const c of all) for (const k of c.split(/\s+/).filter((x) => /^ac-(btn|tab|icon)/.test(x))) m[k] = (m[k] || 0) + 1;
        return m;
      });
      assertNoErrors(diag, { label: "S6A-B01" });
      assert(writesOf(diag).length === 0, "B01 wrote");
      artifacts.states = { ...(artifacts.states || {}), buttons: { panelsChecked: panelsReport.length, multiPrimary: 0, classStats, fields, legacyButtonsRemaining: legacyButtons, note: "6B migrated #consoleReviewNoteAddRef to .ac-btn; 0 legacy .ac-button in migrated Overview/Approvals surfaces." } };
      return { panelsChecked: panelsReport.length, multiPrimary: 0, classStats, fieldWiring: { label: true, describedBy: fields.describedBy, count: fields.countText, acField: fields.acField }, mobile44: true };
    });
  });

  // =====================================================================
  // S6A-B02 states / notices / unavailable / jargon
  // =====================================================================
  await check("S6A-B02", "State coverage & unavailable: approvals detail 503 → error+Retry+recovery; SOP/evidence 503 → error+Retry+recovery (Evidence tab); activity/Q6 503 → error+Retry; DONE Goal tab: goal/controls/steer/takeover/hold one-line unavailable reasons visible, 0 editable fields and 0 rendered controls/buttons (6B removes disabled P4/steer renderers), no fake actions; notices role=status/alert; no bare internal codes in default Overview (en/zh); 0 writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      // approvals detail 503 → error + Retry + recovery
      let failApproval = true;
      await page.route(`**/api/v1/approvals/${approvalId("p6Acceptance")}`, async (route) => {
        if (route.request().method() !== "GET" || !failApproval) return route.continue();
        await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Approval temporarily unavailable" }) });
      });
      await page.goto(approvalUrl("p6Acceptance"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await page.waitForFunction(() => { const e = document.querySelector("#consoleApprovalDetailError"); return Boolean(e && e.getClientRects().length > 0); }, null, { timeout: 20000 });
      await settle(page, { waitMs: 500 });
      let ui = await readUi(page);
      assert(ui.approvals.detailError.exists && ui.approvals.detailError.visible && ui.approvals.detailError.role === "alert", `approval detail error missing/role ${JSON.stringify(ui.approvals.detailError)}`);
      assert(Boolean(ui.approvals.detailError.code), `approval error code missing ${JSON.stringify(ui.approvals.detailError)}`);
      assert(ui.approvals.detailError.text.length > 5 && ui.approvals.detailError.retry, `approval error/retry ${JSON.stringify(ui.approvals.detailError)}`);
      failApproval = false;
      await page.locator("#consoleApprovalDetailRetry").click();
      await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, approvalId("p6Acceptance"), { timeout: 20000 });
      await page.unroute(`**/api/v1/approvals/${approvalId("p6Acceptance")}`);
      // SOP/evidence 503 → error+Retry on Evidence tab; retry recovers.
      let failSop = true;
      await page.route("**/api/v1/tasks/*/sop*", async (route) => { if (!failSop) return route.continue(); await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "SOP down" }) }); });
      await page.route("**/api/v1/tasks/*/evidence-bundles*", async (route) => { if (!failSop) return route.continue(); await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Evidence down" }) }); });
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "evidence");
      await page.waitForFunction(() => { const e = document.querySelector("#consoleSopError"); return Boolean(e && e.getClientRects().length > 0); }, null, { timeout: 20000 });
      await settle(page, { waitMs: 500 });
      const sopErr = await page.evaluate(() => ({ error: Boolean(document.querySelector("#consoleSopError")), role: document.querySelector("#consoleSopError")?.getAttribute("role") || "", retry: Boolean(document.querySelector("#consoleSopRetry")), evError: Boolean(document.querySelector("#consoleEvidenceError")), evRole: document.querySelector("#consoleEvidenceError")?.getAttribute("role") || "", evRetry: Boolean(document.querySelector("#consoleEvidenceRetry")) }));
      assert(sopErr.error && sopErr.role === "alert" && sopErr.retry && sopErr.evError && sopErr.evRole === "alert" && sopErr.evRetry, `SOP/evidence error states ${JSON.stringify(sopErr)}`);
      failSop = false;
      await page.locator("#consoleSopRetry").click();
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleSopStages [data-stage-id]")), null, { timeout: 20000 });
      await page.unroute("**/api/v1/tasks/*/sop*");
      await page.unroute("**/api/v1/tasks/*/evidence-bundles*");
      // Activity/Q6 503 → error + Retry.
      await page.goto(taskUrl("handoffQ6"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "evidence");
      await page.waitForTimeout(700);
      await page.route("**/api/v1/tasks/*/events*", (route) => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Activity down" }) }));
      await page.route("**/api/v1/tasks/*/context-manifests*", (route) => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Context down" }) }));
      await page.locator("#consoleActivityRefresh").click();
      await page.waitForFunction(() => { const e = document.querySelector("#consoleActivityError"); return Boolean(e && e.getClientRects().length > 0); }, null, { timeout: 12000 });
      await page.locator("#consoleContextAuditRefresh").click();
      await page.waitForFunction(() => { const e = document.querySelector("#consoleContextAuditError"); return Boolean(e && e.getClientRects().length > 0); }, null, { timeout: 12000 });
      await settle(page, { waitMs: 450 });
      const actCtx = await page.evaluate(() => ({ act: { error: Boolean(document.querySelector("#consoleActivityError")), role: document.querySelector("#consoleActivityError")?.getAttribute("role") || "", retry: Boolean(document.querySelector("#consoleActivityRetry")) }, ctx: { error: Boolean(document.querySelector("#consoleContextAuditError")), role: document.querySelector("#consoleContextAuditError")?.getAttribute("role") || "", retry: Boolean(document.querySelector("#consoleContextAuditRetry")) } }));
      assert(actCtx.act.error && actCtx.act.role === "alert" && actCtx.act.retry, `activity error state ${JSON.stringify(actCtx.act)}`);
      assert(actCtx.ctx.error && actCtx.ctx.role === "alert" && actCtx.ctx.retry, `Q6 error state ${JSON.stringify(actCtx.ctx)}`);
      await page.unroute("**/api/v1/tasks/*/events*");
      await page.unroute("**/api/v1/tasks/*/context-manifests*");
      // DONE Goal tab unavailable states.
      await page.goto(taskUrl("done"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(700);
      ui = await readUi(page);
      assert(ui.states.goalUnavailable?.visible && ui.states.goalUnavailable.available === "false" && ui.states.goalUnavailable.text.length > 10, `goal unavailable ${JSON.stringify(ui.states.goalUnavailable)}`);
      assert(ui.states.controlsUnavailable?.visible && ui.states.controlsUnavailable.text.length > 10, `controls unavailable ${JSON.stringify(ui.states.controlsUnavailable)}`);
      assert(ui.states.steerUnavailable?.visible && ui.states.steerUnavailable.text.length > 10, `steer unavailable ${JSON.stringify(ui.states.steerUnavailable)}`);
      assert(ui.states.takeoverUnavailable?.visible && ui.states.takeoverUnavailable.text.length > 10, `takeover unavailable ${JSON.stringify(ui.states.takeoverUnavailable)}`);
      assert(ui.states.holdUnavailable?.visible && ui.states.holdUnavailable.text.length > 10, `hold unavailable ${JSON.stringify(ui.states.holdUnavailable)}`);
      const blank = await page.evaluate(() => {
        const vis = (el) => Boolean(el && el.getClientRects().length > 0 && !el.closest("[hidden]"));
        const ids = ["consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover", "consoleHoldArea"];
        const out = {};
        for (const id of ids) { const sec = document.getElementById(id); if (!sec) continue; out[id] = { editableFields: [...sec.querySelectorAll("input:not([type=hidden]), select, textarea")].filter((x) => vis(x) && !x.disabled).length, visibleFields: [...sec.querySelectorAll("input:not([type=hidden]), select, textarea")].filter(vis).length, visibleButtons: [...sec.querySelectorAll("button")].filter(vis).map((b) => (b.textContent || "").trim().slice(0, 20)) }; }
        return out;
      });
      // 6B: unavailable capabilities render only one-line reasons — 0 fields AND 0 buttons/controls.
      assert(blank.consoleGoalRevision.editableFields === 0 && blank.consoleGoalRevision.visibleFields === 0 && blank.consoleGoalRevision.visibleButtons.length === 0, `goal unavailable controls ${JSON.stringify(blank.consoleGoalRevision)}`);
      assert(blank.consoleTakeover.editableFields === 0 && blank.consoleTakeover.visibleFields === 0 && blank.consoleTakeover.visibleButtons.length === 0, `takeover unavailable controls ${JSON.stringify(blank.consoleTakeover)}`);
      assert(blank.consoleControls.editableFields === 0 && blank.consoleControls.visibleFields === 0 && blank.consoleControls.visibleButtons.length === 0, `P4 unavailable controls ${JSON.stringify(blank.consoleControls)}`);
      assert(blank.consoleSteer.editableFields === 0 && blank.consoleSteer.visibleFields === 0 && blank.consoleSteer.visibleButtons.length === 0, `steer unavailable controls ${JSON.stringify(blank.consoleSteer)}`);
      assert(blank.consoleHoldArea.editableFields === 0 && blank.consoleHoldArea.visibleFields === 0 && blank.consoleHoldArea.visibleButtons.length === 0, `hold unavailable controls ${JSON.stringify(blank.consoleHoldArea)}`);
      artifacts.states = { ...(artifacts.states || {}), unavailableOneLiners: { doneGoalTab: blank, note: "6B renders one-line unavailable reasons with 0 fields and 0 buttons for Goal/P4/steer/takeover/hold in unsupported phases." } };
      // Jargon/anomalies in overview (en + zh).
      for (const lang of ["en", "zh"]) {
        await page.goto(taskUrl("reviewA1", { lang, theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await settle(page, { waitMs: 500 });
        const u = await readUi(page);
        const codes = Object.entries(u.overview.jargon).filter(([, n]) => n > 0);
        assert(codes.length === 0, `${lang}: overview internal codes ${JSON.stringify(codes)}`);
        assert(!u.overview.nullText, `${lang}: overview literal null/undefined`);
      }
      assertNoErrors(diag, { label: "S6A-B02", allow503: true });
      assert(writesOf(diag).length === 0, "B02 wrote");
      return { approvalsErrorRetry: true, sopErrorRetry: true, activityQ6ErrorRetry: true, doneUnavailable: true, unavailableOneLiners: "0 fields / 0 buttons for Goal/P4/steer/takeover/hold" };
    });
  });

  // =====================================================================
  // S6A-L01 layout / reflow across tabs, disclosures, dialog, overlays
  // =====================================================================
  if (!CLI.noLayout) {
    await check("S6A-L01", "Layout/reflow: Overview/Approvals (collapsed + preview/note expanded)/Evidence/Goal/confirm dialogs (CANCEL danger + RETURN danger)/palette/dock/help/legacy at 1440/1024/390 en/dark zh/320/200% zoom: 0 horizontal overflow, 0 clipped primary, 0 topbar overlap, 0 mobile <44px targets; tabs fit mobile; dialog/panels within viewport; legacy intact", "P0", async () => {
      const cases = [];
      const add = (name, opts) => cases.push({ name, ...opts });
      for (const cfg of [
        { name: "overview-reviewA1-1440-en", key: "reviewA1", tab: null, w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "overview-reviewA1-390-dark-zh", key: "reviewA1", tab: null, w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "overview-reviewA1-320-en", key: "reviewA1", tab: null, w: 320, h: 700, lang: "en", theme: "light" },
        { name: "overview-reviewA1-720x450-zoom", key: "reviewA1", tab: null, w: 720, h: 450, lang: "en", theme: "light" },
        { name: "overview-running-1440-en", key: "s4Run01", tab: null, w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "overview-blocked-1440-en", key: "blockedLease", tab: null, w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "overview-done-1440-en", key: "done", tab: null, w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "approvals-collapsed-1440-en", key: "reviewA1", tab: "approvals", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "approvals-collapsed-390-dark-zh", key: "reviewA1", tab: "approvals", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "approvals-collapsed-320-en", key: "reviewA1", tab: "approvals", w: 320, h: 700, lang: "en", theme: "light" },
        { name: "approvals-expanded-1440-en", key: "reviewA1", tab: "approvals", expand: true, w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "approvals-expanded-390-dark-zh", key: "reviewA1", tab: "approvals", expand: true, w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "evidence-1440-en", key: "reviewA1", tab: "evidence", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "evidence-390-dark-zh", key: "reviewA1", tab: "evidence", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "goal-running-1440-en", key: "s4Run01", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "goal-done-unavailable-1440-en", key: "done", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "goal-done-unavailable-390-dark-zh", key: "done", tab: "goal", w: 390, h: 844, lang: "zh", theme: "dark" },
      ]) add(cfg.name, { kind: "page", ...cfg });
      add("confirm-cancel-1440-en", { kind: "dialog", key: "a1Decision", choice: "CANCEL", w: 1440, h: 900, lang: "en", theme: "light" });
      add("confirm-cancel-390-dark-zh", { kind: "dialog", key: "a1Decision", choice: "CANCEL", w: 390, h: 844, lang: "zh", theme: "dark" });
      add("confirm-cancel-320-en", { kind: "dialog", key: "a1Decision", choice: "CANCEL", w: 320, h: 700, lang: "en", theme: "light" });
      add("confirm-return-1440-en", { kind: "dialog", key: "pendingQuorumZero", choice: "RETURN", w: 1440, h: 900, lang: "en", theme: "light" });
      add("palette-tasks-1440-en", { kind: "overlay", open: "palette", w: 1440, h: 900, lang: "en", theme: "light" });
      add("dock-needs-390-dark-zh", { kind: "overlay", open: "dock", w: 390, h: 844, lang: "zh", theme: "dark" });
      add("help-tasks-390-en", { kind: "overlay", open: "help", w: 390, h: 844, lang: "en", theme: "light" });
      add("legacy-fallback-1440-en", { kind: "legacy", w: 1440, h: 900, lang: "en", theme: "light" });
      const views = [];
      const issues = [];
      for (const cs of cases) {
        await withPage("carol", { viewport: { width: cs.w, height: cs.h }, lang: cs.lang, theme: cs.theme }, async (page, diag) => {
          try {
            if (cs.kind === "page") {
              await page.goto(taskUrl(cs.key, { lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
              await waitWorkbenchReady(page);
              if (cs.tab) await openWorkbenchTab(page, cs.tab);
              await page.waitForTimeout(cs.tab === "approvals" || cs.tab === "goal" ? 700 : 500);
              if (cs.expand) { await openDisclosure(page, "preview"); await openDisclosure(page, "review-note"); await page.waitForTimeout(450); }
            } else if (cs.kind === "dialog") {
              await page.goto(approvalUrl(cs.key, { lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
              await waitWorkbenchReady(page);
              await openWorkbenchTab(page, "approvals");
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
              await page.waitForTimeout(450);
              await clickChoice(page, cs.choice);
              await waitConfirmDialog(page);
              await page.waitForTimeout(350);
            } else if (cs.kind === "overlay") {
              if (cs.open === "dock") await page.goto(urlFor(state, { project: "P9", view: "needs", lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
              else await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
              await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator")), null, { timeout: 20000 });
              await page.waitForTimeout(500);
              if (cs.open === "palette") { await openProfileMenu(page); await page.locator("#consoleCommandButton").click(); }
              if (cs.open === "dock") await page.locator("#consoleOpenNeedsDock").click();
              if (cs.open === "help") { await openProfileMenu(page); await page.locator("#consoleHelpButton").click(); }
              await page.waitForTimeout(550);
            } else if (cs.kind === "legacy") {
              await page.goto(taskUrl("p4Running", { legacy: "1", lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
              await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 20000 });
              await page.waitForTimeout(450);
            }
            const audit = await layoutAudit(page);
            const local = [];
            if (audit.horizontalOverflow) local.push(`overflow ${audit.overflowPx}px`);
            if (audit.primaryClipped.length) local.push(`clipped ${JSON.stringify(audit.primaryClipped.map((c) => `${c.tag}#${c.id}`).slice(0, 3))}`);
            if (audit.topbarOverlaps.length) local.push(`topbar overlaps ${JSON.stringify(audit.topbarOverlaps.map((o) => `${o.a.id}/${o.b.id}`).slice(0, 3))}`);
            if (cs.w <= 390 && audit.smallConsoleTargets.length) local.push(`<44px ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 5))}`);
            if (cs.kind === "page") {
              const tabs = await page.evaluate(() => { const t = document.querySelector("#consoleWorkspaceTabs"); if (!t) return null; const r = t.getBoundingClientRect(); return { x: Math.round(r.x), w: Math.round(r.width), h: Math.round(r.height) }; });
              if (!tabs || tabs.x < -1 || tabs.x + tabs.w > cs.w + 1) local.push(`tabs outside viewport ${JSON.stringify(tabs)}`);
              if (cs.tab === "approvals") {
                const visPanels = await page.evaluate(() => [...document.querySelectorAll("[data-tab-panel]")].filter((p) => !p.hidden).map((p) => p.getAttribute("data-tab-panel")));
                if (visPanels.join(",") !== "approvals") local.push(`approvals panel not visible ${JSON.stringify(visPanels)}`);
              }
            }
            if (cs.kind === "dialog") {
              const rect = await page.evaluate(() => { const r = document.querySelector("#consoleConfirmPanel")?.getBoundingClientRect(); return r ? { x: Math.round(r.x), w: Math.round(r.width), y: Math.round(r.y), h: Math.round(r.height) } : null; });
              if (!rect || rect.x < -1 || rect.x + rect.w > cs.w + 1 || rect.y < -1 || rect.y + rect.h > cs.h + 2) local.push(`dialog panel outside viewport ${JSON.stringify(rect)}`);
              const vis = await readConfirmDialog(page);
              if (!vis.visible || !vis.focusInside) local.push(`dialog not visible/focused ${JSON.stringify({ v: vis.visible, f: vis.focusInside })}`);
            }
            if (cs.kind === "overlay") {
              const panel = await page.evaluate((open) => { const id = open === "palette" ? "#consolePalettePanel" : open === "dock" ? "#consoleNeedsDockPanel" : "#consoleShortcutsPanel"; const r = document.querySelector(id)?.getBoundingClientRect(); return r ? { x: Math.round(r.x), w: Math.round(r.width), y: Math.round(r.y), h: Math.round(r.height) } : null; }, cs.open);
              if (!panel || panel.x < -1 || panel.x + panel.w > cs.w + 1) local.push(`overlay panel outside viewport ${JSON.stringify(panel)}`);
            }
            const allow503 = false;
            assertNoErrors(diag, { allow503, label: `S6A-L01 ${cs.name}` });
            views.push({ name: cs.name, kind: cs.kind, width: cs.w, height: cs.h, lang: cs.lang, theme: cs.theme, overflowPx: audit.overflowPx, clipped: audit.primaryClipped.length, topbar: audit.topbarOverlaps.length, small: audit.smallConsoleTargets.length, issues: local });
            if (local.length) issues.push({ name: cs.name, issues: local });
          } finally {
            await page.keyboard.press("Escape").catch(() => {});
          }
        });
      }
      assert(issues.length === 0, `layout issues: ${JSON.stringify(issues.slice(0, 8))}`);
      artifacts.layout = { views, issues: 0 };
      assert(writesOf(allDiags[allDiags.length - 1]).length >= 0, "noop");
      return { views: views.length, issues: 0, overflowViews: views.filter((v) => v.overflowPx > 0).length, clippedViews: views.filter((v) => v.clipped > 0).length, mobileSmallTargets: views.filter((v) => v.width <= 390).reduce((n, v) => n + v.small, 0) };
    });
  }

  // =====================================================================
  // S6A-X01 axe-core across Stage 6A surfaces
  // =====================================================================
  if (!CLI.noAxe) {
    await check("S6A-X01", "axe-core: Overview (reviewA1/RUNNING/DONE en + zh/dark 390), Approvals collapsed/expanded, confirm dialogs (CANCEL/RETURN, en + zh/dark 390), Evidence & Goal tabs, palette/dock/help: 0 critical / 0 serious / 0 moderate violations", "P0", async () => {
      const cases = [];
      for (const c of [
        { name: "overview-reviewA1-1440", key: "reviewA1", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "overview-running-1440", key: "s4Run01", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "overview-done-1440", key: "done", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "overview-reviewA1-390-dark-zh", key: "reviewA1", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "approvals-collapsed-1440", key: "reviewA1", tab: "approvals", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "approvals-expanded-1440", key: "reviewA1", tab: "approvals", expand: true, w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "approvals-expanded-390-dark-zh", key: "reviewA1", tab: "approvals", expand: true, w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "evidence-1440", key: "reviewA1", tab: "evidence", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "goal-done-1440", key: "done", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
      ]) cases.push({ kind: "page", ...c });
      cases.push({ kind: "dialog", name: "confirm-cancel-1440", key: "a1Decision", choice: "CANCEL", w: 1440, h: 900, lang: "en", theme: "light" });
      cases.push({ kind: "dialog", name: "confirm-cancel-390-dark-zh", key: "a1Decision", choice: "CANCEL", w: 390, h: 844, lang: "zh", theme: "dark" });
      cases.push({ kind: "dialog", name: "confirm-return-1440", key: "pendingQuorumZero", choice: "RETURN", w: 1440, h: 900, lang: "en", theme: "light" });
      cases.push({ kind: "overlay", name: "palette-1440", open: "palette", w: 1440, h: 900, lang: "en", theme: "light" });
      cases.push({ kind: "overlay", name: "dock-390-dark-zh", open: "dock", w: 390, h: 844, lang: "zh", theme: "dark" });
      cases.push({ kind: "overlay", name: "help-1440", open: "help", w: 1440, h: 900, lang: "en", theme: "light" });
      const runs = [];
      const bad = [];
      for (const cs of cases) {
        await withPage("carol", { viewport: { width: cs.w, height: cs.h }, lang: cs.lang, theme: cs.theme }, async (page) => {
          if (cs.kind === "page") {
            await page.goto(taskUrl(cs.key, { lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(page);
            if (cs.tab) await openWorkbenchTab(page, cs.tab);
            await page.waitForTimeout(cs.tab === "approvals" || cs.tab === "goal" ? 750 : 550);
            if (cs.expand) { await openDisclosure(page, "preview"); await openDisclosure(page, "review-note"); await page.waitForTimeout(400); }
          } else if (cs.kind === "dialog") {
            await page.goto(approvalUrl(cs.key, { lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(page);
            await openWorkbenchTab(page, "approvals");
            await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
            await page.waitForTimeout(450);
            await clickChoice(page, cs.choice);
            await waitConfirmDialog(page);
            await page.waitForTimeout(400);
          } else {
            if (cs.open === "dock") await page.goto(urlFor(state, { project: "P9", view: "needs", lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
            else await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
            await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator")), null, { timeout: 20000 });
            await page.waitForTimeout(500);
            if (cs.open === "palette") { await openProfileMenu(page); await page.locator("#consoleCommandButton").click(); }
            if (cs.open === "dock") await page.locator("#consoleOpenNeedsDock").click();
            if (cs.open === "help") { await openProfileMenu(page); await page.locator("#consoleHelpButton").click(); }
            await page.waitForTimeout(550);
          }
          const res = await axeScan(page);
          const counts = res.counts || {};
          const v = { name: cs.name, vp: `${cs.w}x${cs.h}`, lang: cs.lang, theme: cs.theme, critical: counts.critical || 0, serious: counts.serious || 0, moderate: counts.moderate || 0, minor: counts.minor || 0, violations: (res.violations || []).map((x) => ({ id: x.id, impact: x.impact, nodes: x.nodes.length, targets: x.nodes.slice(0, 3).map((n) => n.target) })) };
          runs.push(v);
          if (v.critical || v.serious || v.moderate) bad.push(v);
          await page.keyboard.press("Escape").catch(() => {});
        });
      }
      assert(bad.length === 0, `axe violations: ${JSON.stringify(bad).slice(0, 1600)}`);
      artifacts.axe = { runs, bad: 0 };
      return { runs: runs.length, critical: 0, serious: 0, moderate: 0 };
    });
  }

  // =====================================================================
  // S6A-W01 write ledger + final states
  // =====================================================================
  await check("S6A-W01", "Write ledger & final states: all page writes are exactly the 4 decision POSTs (2 accepted: reviewA1 CORRECT + pendingMaker RETURN; 2 rejected route-mocked: 409 + network); stale pre-check/disabled/cancel paths 0 POST; 1 API stale-setup decision; final server states (reviewA1 PENDING 1/2, pendingMaker DECIDED/1, a1Pending PENDING 1/2, p6Acceptance PENDING 0/1, pendingQuorumZero PENDING 0/2, a1Decision PENDING 0/2, finalExpired EXPIRED, steerCorrecting DECIDED); untouched pending unchanged; no note/annotation leaks; storage only prefs; no auto-decision; 0 non-decision page writes", "P0", async () => {
    // Aggregate every page diagnostic from this run.
    const allDecisionPosts = [];
    const allNonDecisionWrites = [];
    for (const diag of allDiags) {
      for (const r of diag.requests || []) {
        if (["GET", "HEAD", "OPTIONS"].includes(r.method)) continue;
        if (r.method === "POST" && /\/decisions$/.test(new URL(r.url).pathname)) allDecisionPosts.push({ pathname: new URL(r.url).pathname });
        else allNonDecisionWrites.push({ method: r.method, pathname: new URL(r.url).pathname });
      }
    }
    const byApproval = {};
    for (const p of allDecisionPosts) byApproval[p.pathname] = (byApproval[p.pathname] || 0) + 1;
    const expectedPosts = {
      [`/api/v1/approvals/${approvalId("reviewA1")}/decisions`]: 1,
      [`/api/v1/approvals/${approvalId("pendingMaker")}/decisions`]: 1,
      [`/api/v1/approvals/${approvalId("p6Acceptance")}/decisions`]: 2,
    };
    assert(JSON.stringify(Object.keys(byApproval).sort()) === JSON.stringify(Object.keys(expectedPosts).sort()) && Object.entries(expectedPosts).every(([k, n]) => byApproval[k] === n), `decision POST ledger ${JSON.stringify(byApproval)} expected ${JSON.stringify(expectedPosts)}`);
    assert(allDecisionPosts.length === 4, `decision POST total ${allDecisionPosts.length}`);
    assert(allNonDecisionWrites.length === 0, `non-decision page writes: ${JSON.stringify(allNonDecisionWrites.slice(0, 8))}`);
    // API stale-setup decision recorded separately.
    assert(fixtures.decisions.accepted.length === 2 && fixtures.apiDecisions.length === 1, `fixtures ${JSON.stringify({ acc: fixtures.decisions.accepted, api: fixtures.apiDecisions })}`);
    // Final server states.
    const finalStates = {
      reviewA1: (await api("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body,
      pendingMaker: (await api("carol", `/v1/approvals/${approvalId("pendingMaker")}`)).body,
      a1Pending: (await api("carol", `/v1/approvals/${approvalId("a1Pending")}`)).body,
      p6Acceptance: (await api("carol", `/v1/approvals/${approvalId("p6Acceptance")}`)).body,
      pendingQuorumZero: (await api("carol", `/v1/approvals/${approvalId("pendingQuorumZero")}`)).body,
      a1Decision: (await api("carol", `/v1/approvals/${approvalId("a1Decision")}`)).body,
      finalExpired: (await api("carol", `/v1/approvals/${approvalId("finalExpired")}`)).body,
      steerCorrecting: (await api("carol", `/v1/approvals/${approvalId("steerCorrecting")}`)).body,
      a2Decision: (await api("carol", `/v1/approvals/${approvalId("a2Decision")}`)).body,
      pendingQuorumPartial: (await api("carol", `/v1/approvals/${approvalId("pendingQuorumPartial")}`)).body,
    };
    const s = Object.fromEntries(Object.entries(finalStates).map(([k, v]) => [k, { state: v.state, decisionCount: v.decisionCount, remaining: v.approvalsRemaining, choice: v.decision?.choice || v.decisions?.[0]?.choice || null }]));
    assert(s.reviewA1.state === "PENDING" && s.reviewA1.decisionCount === 1 && s.reviewA1.remaining === 1, `reviewA1 final ${JSON.stringify(s.reviewA1)}`);
    assert(s.pendingMaker.state === "DECIDED" && s.pendingMaker.decisionCount === 1, `pendingMaker final ${JSON.stringify(s.pendingMaker)}`);
    assert(s.a1Pending.state === "PENDING" && s.a1Pending.decisionCount === 1 && s.a1Pending.remaining === 1, `a1Pending final ${JSON.stringify(s.a1Pending)}`);
    assert(s.p6Acceptance.state === "PENDING" && s.p6Acceptance.decisionCount === 0, `p6Acceptance final ${JSON.stringify(s.p6Acceptance)}`);
    assert(s.pendingQuorumZero.state === "PENDING" && s.pendingQuorumZero.decisionCount === 0, `pendingQuorumZero final ${JSON.stringify(s.pendingQuorumZero)}`);
    assert(s.a1Decision.state === "PENDING" && s.a1Decision.decisionCount === 0, `a1Decision final ${JSON.stringify(s.a1Decision)}`);
    assert(s.finalExpired.state === "EXPIRED", `finalExpired final ${JSON.stringify(s.finalExpired)}`);
    assert(s.steerCorrecting.state === "DECIDED", `steerCorrecting final ${JSON.stringify(s.steerCorrecting)}`);
    assert(s.a2Decision.state === "PENDING" && s.a2Decision.decisionCount === 1, `a2Decision untouched ${JSON.stringify(s.a2Decision)}`);
    assert(s.pendingQuorumPartial.state === "PENDING", `pendingQuorumPartial untouched ${JSON.stringify(s.pendingQuorumPartial)}`);
    // Storage only prefs; notes never persisted/sent.
    const storagePage = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
      await page.goto(approvalUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(500);
      return page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort(), localDump: JSON.stringify({ ...localStorage }) }));
    });
    assert(storagePage.local.every((k) => k.startsWith("ac.ui.v1.")) && storagePage.session.length === 0, `storage ${JSON.stringify({ l: storagePage.local, s: storagePage.session })}`);
    assert(!/Stage 6A|review note/i.test(storagePage.localDump), "note text leaked to localStorage");
    assertNoErrors(allDiags[allDiags.length - 1], { label: "S6A-W01 storage page" });
    const ledger = {
      pageDecisionPosts: byApproval,
      pageDecisionTotal: allDecisionPosts.length,
      acceptedPageDecisions: fixtures.decisions.accepted,
      rejectedPageDecisions: [{ check: "S6A-A06", path: "/api/v1/approvals/approval-25/decisions", reason: "409" }, { check: "S6A-A06", path: "/api/v1/approvals/approval-25/decisions", reason: "network" }],
      apiDecisions: fixtures.apiDecisions,
      nonDecisionPageWrites: allNonDecisionWrites.length,
      autoDecisions: 0,
      annotationOrNoteWrites: 0,
      storage: { local: storagePage.local, session: storagePage.session },
      finalStates: s,
    };
    artifacts.writeLedger = ledger;
    return ledger;
  });

  // ---------------------------------------------------------------------
  // Evidence payload
  // ---------------------------------------------------------------------
  const generatedAt = new Date().toISOString();
  const summary = {
    total: checksMeta.length,
    pass: checksMeta.filter((c) => c.status === "passed").length,
    fail: checksMeta.filter((c) => c.status === "failed").length,
    skip: 0,
    warn: 0,
  };
  const metricsPath = path.join(EVIDENCE_DIR, "metrics.json");
  const metrics = fs.existsSync(metricsPath) ? JSON.parse(fs.readFileSync(metricsPath, "utf8")) : null;
  const regDir = path.join(EVIDENCE_DIR, "regression");
  const regFiles = {
    stage1: "stage1-checks-on-stage6a-tree.json",
    stage2: "stage2-checks-on-stage6a-tree.json",
    stage3a: "stage3a-checks-on-stage6a-tree.json",
    stage3b: "stage3b-checks-on-stage6a-tree.json",
    stage4: "stage4-checks-on-stage6a-tree.json",
    stage5: "stage5-checks-on-stage6a-tree.json",
    rename: "rename-checks-on-stage6a-tree.json",
  };
  const regs = {};
  for (const [key, file] of Object.entries(regFiles)) {
    const full = path.join(regDir, file);
    if (!fs.existsSync(full)) { regs[key] = null; continue; }
    const data = JSON.parse(fs.readFileSync(full, "utf8"));
    regs[key] = { path: relPath(full), sha256: crypto.createHash("sha256").update(fs.readFileSync(full)).digest("hex"), summary: data.summary, webDigest: data.provenance?.candidate?.hashTree?.["clients/web"]?.sha256 || data.provenance?.candidate?.web?.sha256 || null };
  }
  const baselinePath = path.join(REPO_ROOT, "quality/ui/test_baseline_stage6a.json");
  const baseline = fs.existsSync(baselinePath) ? JSON.parse(fs.readFileSync(baselinePath, "utf8")) : null;
  const payload = {
    schemaVersion: "1",
    task: "task-157 (Stage 6A checks: tabs, simplified Overview/Approvals, shared confirm dialog, states, metrics)",
    generatedAt,
    startedAt: STARTED_AT,
    finishedAt: new Date().toISOString(),
    environment: environmentInfo(),
    fixture: { mode: "--stage5", fixedNow: state.fixedNow, tasks: Object.keys(state.tasks).length },
    checks: checksMeta,
    summary,
    artifacts,
    metrics: metrics ? { path: relPath(metricsPath), pass: metrics.pass, targets: metrics.targets, assertions: metrics.assertions } : null,
    regressions: regs,
    baseline,
    limitations: [
      "Stage 6A scope: shared confirm dialog applies to approval non-positive choices only; P4/P6/P3/Hold/steer keep their existing 6A flows in Goal & Controls (shared-confirm migration + Evidence/SOP & Goal/Controls simplification are 6B).",
      "Disabled P4/steer controls remain rendered in Goal & Controls for unsupported phases in 6A (goal/takeover/hold unavailable states are one-line reasons; P4/steer renderers unchanged pending 6B).",
      "Evidence/SOP tab retains current expanded renderers (SOP stages/gates, evidence assertions, activity, Q6) pending 6B; Overview/Approvals simplification + tabs + disclosures + confirm dialog are delivered in 6A.",
      "Takeover/P4/P6 confirm dialogs are not part of 6A; existing inline confirm blocks remain and are covered by S3B/S4/S5 regression.",
      "Metrics measured on fixture tasks at 1440x900 light/en unless noted; baseline values from evidence/ui/simplify/audit.json (frozen web d2438140).",
    ],
  };
  fs.mkdirSync(path.dirname(CHECKS_PATH), { recursive: true });
  fs.writeFileSync(CHECKS_PATH, `${JSON.stringify(payload, null, 2)}\n`);
  console.log(`Stage 6A checks: ${JSON.stringify(summary)} -> ${relPath(CHECKS_PATH)}`);
  if (failures.length) {
    console.log(`Failures: ${JSON.stringify(failures.map((f) => f.id))}`);
    process.exitCode = 1;
  }
}

try {
  await main();
} catch (error) {
  console.error(error && error.stack ? error.stack : String(error));
  process.exitCode = 2;
} finally {
  if (browser) await browser.close().catch(() => {});
  if (fixture) await fixture.stop().catch(() => {});
}
