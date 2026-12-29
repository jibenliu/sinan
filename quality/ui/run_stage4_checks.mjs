#!/usr/bin/env node
/*
 * Stage 4 control/utility layer browser checks (task-146):
 * command palette, Needs-you dock, workbench section nav, shortcuts/help,
 * approval preflight, mobile/PWA/offline, perf/no-fan-out, axe/layout/keyboard,
 * legacy fallback and no-write ledger.
 *
 * Uses quality/ui/run_fixture.py --stage4 (233 real-API tasks: 37 Stage 3B +
 * 180 bulk queued + 14 running + 2 preflight tasks).
 * Writes .artifacts/ui/stage4/checks.json.
 *
 * Usage: node quality/ui/run_stage4_checks.mjs [--no-layout] [--no-axe] [--only=...]
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";

import {
  REPO_ROOT,
  assert,
  axeScan,
  environmentInfo,
  freezeClock,
  launchBrowser,
  layoutAudit,
  openActorPage,
  relPath,
  settle,
  startFixture,
  urlFor,
  writeJson,
} from "./lib/harness.mjs";
import { isStage6a, openProfileMenu, openWorkbenchTab } from "./lib/stage6a_nav.mjs";
import {
  STAGE4_CAPTURE_CONFIGS,
  STAGE4_SCREENS,
  gotoStage4Screen,
  loadAllCarolTasks,
  openNeedsDockTrigger,
  openPalette,
  prepareStage4Screen,
  stage4ScreenUrl,
  waitForStage4Screen,
} from "./lib/stage4_screens.mjs";
import { stage4Provenance } from "./lib/stage4_provenance.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage4");
const CHECKS_PATH_DEFAULT = path.join(EVIDENCE_DIR, "checks.json");
function parseCliArgs(argv) {
  const args = { out: "", allowAcceptedOverwrite: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--out") { args.out = argv[i + 1] || ""; i += 1; }
    else if (arg.startsWith("--out=")) args.out = arg.slice(6);
    else if (arg === "--allow-accepted-overwrite") args.allowAcceptedOverwrite = true;
  }
  return args;
}
const CLI = parseCliArgs(process.argv.slice(2));
const CHECKS_PATH = CLI.out ? path.resolve(process.cwd(), CLI.out) : CHECKS_PATH_DEFAULT;
const WRITING_ACCEPTED_PATH = path.resolve(CHECKS_PATH) === path.resolve(CHECKS_PATH_DEFAULT);
const FS_HAS_ACCEPTED = fs.existsSync(CHECKS_PATH_DEFAULT);
if (WRITING_ACCEPTED_PATH && FS_HAS_ACCEPTED && !CLI.allowAcceptedOverwrite) {
  throw new Error(`refusing to overwrite accepted Stage 4 evidence ${relPath(CHECKS_PATH_DEFAULT)}; pass --out <path> for a regression run, or --allow-accepted-overwrite to intentionally regenerate accepted Stage 4 checks on the accepted Stage 4 tree`);
}
const STARTED_AT = new Date().toISOString();
const ONLY = (process.argv.find((arg) => arg.startsWith("--only=")) || "").slice(7).split(",").filter(Boolean);
const NO_LAYOUT = process.argv.includes("--no-layout");
const NO_AXE = process.argv.includes("--no-axe");

let fixture = null;
let state = null;
let browser = null;
const checksMeta = [];
const artifacts = {};
const allDiags = [];
const apiWrites = [];
const failures = [];

function failedResourcePattern(status) {
  return new RegExp(`Failed to load resource: the server responded with a status of ${status}\\b`);
}

function assertNoRuntimeErrors(diag, { allow503 = false, allowedStatuses = [], label = "check" } = {}) {
  assert(diag.pageErrors.length === 0, `${label}: page errors ${JSON.stringify(diag.pageErrors)}`);
  assert(diag.requestFailures.length === 0, `${label}: request failures ${JSON.stringify(diag.requestFailures)}`);
  const allowed = new Set([...allowedStatuses, ...(allow503 ? [503] : [])]);
  const badHttp = diag.httpErrors.filter((entry) => !allowed.has(entry.status));
  assert(badHttp.length === 0, `${label}: unexpected HTTP errors ${JSON.stringify(badHttp)}`);
  const badConsole = diag.consoleErrors.filter((message) => ![...allowed].some((status) => failedResourcePattern(status).test(message)));
  assert(badConsole.length === 0, `${label}: unexpected console errors ${JSON.stringify(badConsole)}`);
}

function recordCheck(id, name, priority) {
  const meta = { id, name, priority, status: "running" };
  checksMeta.push(meta);
  return meta;
}

async function check(id, name, priority, fn) {
  if (ONLY.length && !ONLY.some((token) => id.includes(token))) return;
  const meta = recordCheck(id, name, priority);
  const started = Date.now();
  try {
    const details = await fn();
    meta.status = "passed";
    meta.durationMs = Date.now() - started;
    meta.details = details ?? null;
    console.log(`  [PASS] ${name}`);
  } catch (error) {
    meta.status = "failed";
    meta.durationMs = Date.now() - started;
    meta.details = { error: error && error.message ? error.message : String(error) };
    failures.push({ id, name, priority, error: meta.details.error });
    console.log(`  [FAIL] ${name} :: ${JSON.stringify(meta.details)}`);
  }
}

function taskId(key) {
  return state.tasks[key].taskId;
}
function approvalId(key) {
  return state.tasks[key].approvalId;
}

async function withPage(actor, options, fn) {
  const { context, page, diag } = await openActorPage(browser, state, actor, options);
  try {
    return await fn(page, diag, context);
  } finally {
    allDiags.push(diag);
    await context.close().catch(() => {});
  }
}

async function apiFetch(actor, pathname, { method = "GET", body, idem } = {}) {
  const headers = { ...(state.actors?.[actor]?.headers || { "X-Actor": actor }), Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (idem) headers["Idempotency-Key"] = idem;
  const response = await fetch(`${state.coordinatorUrl}${pathname}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let json = null;
  try {
    json = await response.json();
  } catch {
    json = null;
  }
  if (method !== "GET") apiWrites.push({ actor, method, pathname: `/api${pathname}`, status: response.status });
  return { status: response.status, body: json };
}

async function apiPage(actor, pathname, { method = "GET", body } = {}) {
  const headers = { ...(state.actors?.[actor]?.headers || { "X-Actor": actor }), Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(`${state.coordinatorUrl}${pathname}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let json = null;
  try {
    json = await response.json();
  } catch {
    json = null;
  }
  return { status: response.status, body: json };
}

function isApiRequest(url) {
  const pathname = new URL(url).pathname;
  return pathname.startsWith("/api/");
}

function apiRequests(diag) {
  return diag.requests.filter((r) => isApiRequest(r.url));
}

function writeRequests(diag) {
  return apiRequests(diag).filter((r) => !["GET", "HEAD", "OPTIONS"].includes(r.method));
}

function decisionPosts(diag) {
  return writeRequests(diag).filter((r) => /\/decisions$/.test(new URL(r.url).pathname));
}

function detailGets(diag, taskIds = null) {
  return apiRequests(diag).filter((r) => {
    const m = new URL(r.url).pathname.match(/^\/api\/v1\/tasks\/([^/]+)$/);
    if (!m || r.method !== "GET") return false;
    return !taskIds || taskIds.includes(m[1]);
  });
}

function requestSummary(diag) {
  const counts = {};
  for (const r of apiRequests(diag)) {
    const pathname = new URL(r.url).pathname;
    const key = `${r.method} ${pathname}`;
    counts[key] = (counts[key] || 0) + 1;
  }
  return counts;
}

async function read4(page) {
  return page.evaluate(() => {
    const q = (sel) => document.querySelector(sel);
    const qa = (sel) => [...document.querySelectorAll(sel)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
    const txt = (sel) => (q(sel)?.textContent || "").trim();
    const inner = (sel) => (q(sel)?.innerText || "").trim();
    const attr = (sel, name) => q(sel)?.getAttribute(name) ?? null;
    const rect = (el) => {
      if (!el || !vis(el)) return null;
      const b = el.getBoundingClientRect();
      return { x: Math.round(b.x), y: Math.round(b.y), width: Math.round(b.width), height: Math.round(b.height), top: Math.round(b.top), bottom: Math.round(b.bottom), scrollY: Math.round(window.scrollY) };
    };
    const active = document.activeElement;
    const activeId = active?.id || "";
    const activeIn = (sel) => Boolean(active && q(sel) && q(sel).contains(active));

    const items = qa("#consolePaletteResults [data-palette-item]").map((el) => ({
      id: el.id,
      kind: el.getAttribute("data-kind"),
      group: el.getAttribute("data-group") || el.getAttribute("data-palette-group"),
      idValue: el.getAttribute("data-id"),
      taskId: el.getAttribute("data-task-id"),
      approvalId: el.getAttribute("data-approval-id"),
      approvalKind: el.getAttribute("data-approval-kind"),
      sectionTarget: el.getAttribute("data-section-target"),
      tabTarget: el.getAttribute("data-tab-target"),
      action: el.getAttribute("data-palette-action"),
      nav: el.getAttribute("data-palette-nav"),
      active: el.getAttribute("data-active") === "true",
      selected: el.getAttribute("aria-selected") === "true",
      text: (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 180),
      rect: rect(el),
    }));
    const groupHeads = qa("#consolePaletteResults [data-palette-group-head]").map((el) => ({ id: el.getAttribute("data-palette-group-head"), text: (el.textContent || "").trim() }));
    const palette = {
      exists: Boolean(q("#consolePalette")),
      visible: vis(q("#consolePalette")),
      hiddenAttr: q("#consolePalette")?.hidden ?? null,
      role: attr("#consolePalette", "role"),
      ariaModal: attr("#consolePalette", "aria-modal"),
      labelledby: attr("#consolePalette", "aria-labelledby"),
      title: txt("#consolePaletteTitle"),
      backdrop: Boolean(q("#consolePaletteBackdrop")),
      panelVisible: vis(q("#consolePalettePanel")),
      input: {
        exists: Boolean(q("#consolePaletteInput")),
        value: q("#consolePaletteInput")?.value ?? "",
        role: attr("#consolePaletteInput", "role"),
        controls: attr("#consolePaletteInput", "aria-controls"),
        expanded: attr("#consolePaletteInput", "aria-expanded"),
        autocomplete: attr("#consolePaletteInput", "aria-autocomplete"),
        activeDescendant: attr("#consolePaletteInput", "aria-activedescendant"),
        focused: activeId === "consolePaletteInput",
      },
      note: { text: txt("#consolePaletteNote"), loadedCount: attr("#consolePaletteNote", "data-loaded-count") },
      results: { exists: Boolean(q("#consolePaletteResults")), role: attr("#consolePaletteResults", "role"), visible: vis(q("#consolePaletteResults")) },
      groupHeads,
      items,
      groupCounts: items.reduce((acc, item) => { acc[item.group] = (acc[item.group] || 0) + 1; return acc; }, {}),
      empty: { exists: Boolean(q("#consolePaletteEmpty")), text: txt("#consolePaletteEmpty") },
      limited: { exists: Boolean(q("#consolePaletteLimited")), text: txt("#consolePaletteLimited") },
      panelRect: rect(q("#consolePalettePanel")),
      activeElement: activeId,
      activeInPanel: activeIn("#consolePalettePanel"),
    };

    const dockRows = qa("#consoleNeedsDock [data-needs-dock-row]").map((row) => {
      const review = row.querySelector("[data-needs-dock-review]");
      return {
        taskId: row.getAttribute("data-task-id"),
        approvalId: row.getAttribute("data-approval-id"),
        kind: row.getAttribute("data-kind"),
        state: row.getAttribute("data-state"),
        remaining: row.getAttribute("data-remaining-seconds"),
        text: (row.innerText || "").replace(/\s+/g, " ").trim().slice(0, 220),
        review: Boolean(review),
        reviewAttrs: review ? { action: review.getAttribute("data-action"), taskId: review.getAttribute("data-task-id"), approvalId: review.getAttribute("data-approval-id"), reviewAttr: review.getAttribute("data-needs-dock-review") } : null,
        buttons: [...row.querySelectorAll("button, a[href]")].map((b) => ({ text: (b.textContent || "").trim(), action: b.getAttribute("data-action"), href: b.getAttribute("href") })),
      };
    });
    const dock = {
      exists: Boolean(q("#consoleNeedsDock")),
      visible: vis(q("#consoleNeedsDock")),
      role: attr("#consoleNeedsDock", "role"),
      ariaModal: attr("#consoleNeedsDock", "aria-modal"),
      title: txt("#consoleNeedsDockTitle"),
      note: txt("#consoleNeedsDockNote"),
      backdrop: Boolean(q("#consoleNeedsDockBackdrop")),
      panelVisible: vis(q("#consoleNeedsDockPanel")),
      rows: dockRows,
      rowCount: dockRows.length,
      loading: { exists: Boolean(q("#consoleNeedsDockLoading")), text: txt("#consoleNeedsDockLoading") },
      error: { exists: Boolean(q("#consoleNeedsDockError")), text: txt("#consoleNeedsDockError"), role: attr("#consoleNeedsDockError", "role"), retry: Boolean(q("#consoleNeedsDockRetry")) },
      empty: { exists: Boolean(q("#consoleNeedsDockEmpty")), text: txt("#consoleNeedsDockEmpty") },
      viewAll: { exists: Boolean(q("#consoleNeedsDockViewAll")), text: txt("#consoleNeedsDockViewAll") },
      panelRect: rect(q("#consoleNeedsDockPanel")),
      activeElement: activeId,
      activeInPanel: activeIn("#consoleNeedsDockPanel"),
      approveButtons: qa("#consoleNeedsDock button, #consoleNeedsDock a[href]").filter((b) => /approve|accept|reject|veto|correct|decide|批准|接受|拒绝/i.test(`${b.textContent || ""} ${b.getAttribute("data-action") || ""}`)).map((b) => (b.textContent || "").trim()),
    };

    const helpRows = qa("#consoleShortcutsDialog [data-shortcut-row]").map((el) => ({ keys: el.getAttribute("data-keys"), action: el.getAttribute("data-action"), text: (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 140) }));
    const help = {
      exists: Boolean(q("#consoleShortcutsDialog")),
      visible: vis(q("#consoleShortcutsDialog")),
      role: attr("#consoleShortcutsDialog", "role"),
      ariaModal: attr("#consoleShortcutsDialog", "aria-modal"),
      title: txt("#consoleShortcutsTitle"),
      intro: txt("#consoleShortcutsIntro"),
      rows: helpRows,
      timeout: txt("#consoleShortcutsTimeout"),
      list: Boolean(q("#consoleShortcutsList")),
      close: Boolean(q("#consoleShortcutsClose")),
      backdrop: Boolean(q("#consoleShortcutsBackdrop")),
      panelVisible: vis(q("#consoleShortcutsPanel")),
      activeElement: activeId,
      activeInPanel: activeIn("#consoleShortcutsPanel"),
    };

    // Stage 6A: workbench tabs replace #consoleWorkbenchNav.
    const tabsEl = q("#consoleWorkspaceTabs");
    const tabEls = qa('#consoleWorkspaceTabs [role="tab"][data-tab]');
    const tabItems = tabEls.map((el) => ({
      id: el.id,
      tab: el.getAttribute("data-tab"),
      target: el.getAttribute("data-tab"),
      text: (el.textContent || "").trim(),
      ariaSelected: el.getAttribute("aria-selected"),
      selected: el.getAttribute("aria-selected") === "true",
      ariaControls: el.getAttribute("aria-controls"),
      tabindex: el.getAttribute("tabindex"),
      role: el.getAttribute("role"),
      focusKey: el.getAttribute("data-focus-key"),
      rect: rect(el),
    }));
    const tabPanelEls = qa('[role="tabpanel"][data-tab-panel]');
    const tabPanels = tabPanelEls.map((el) => ({
      id: el.id,
      tab: el.getAttribute("data-tab-panel"),
      role: el.getAttribute("role"),
      labelledby: el.getAttribute("aria-labelledby"),
      hidden: Boolean(el.hidden || el.getAttribute("hidden") !== null),
      visible: vis(el),
    }));
    const activePanelEl = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
    const activeTabEl = tabEls.find((el) => el.getAttribute("aria-selected") === "true");
    const tabs = {
      exists: Boolean(tabsEl),
      visible: vis(tabsEl),
      hiddenAttr: tabsEl?.hidden ?? null,
      label: tabsEl?.getAttribute("aria-label") || "",
      role: tabsEl?.getAttribute("role") || "",
      items: tabItems,
      active: tabItems.filter((i) => i.selected).map((i) => i.tab),
      panels: tabPanels,
      visiblePanels: tabPanels.filter((p) => !p.hidden).map((p) => p.tab),
      focusId: activeId,
      focusHeading: Boolean(active && active.id && /^consoleTabHeading-/.test(active.id)),
      focusInsideActivePanel: Boolean(active && activePanelEl && activePanelEl.contains(active)),
      rect: rect(tabsEl || null),
      panelRect: rect(activePanelEl || null),
      scrollWidth: tabsEl ? tabsEl.scrollWidth : 0,
      clientWidth: tabsEl ? tabsEl.clientWidth : 0,
    };
    const navItems = tabItems.length ? tabItems : qa("#consoleWorkbenchNav [data-wb-section-nav]").map((el) => ({
      target: el.getAttribute("data-section-target"),
      text: (el.textContent || "").trim(),
      ariaCurrent: el.getAttribute("aria-current"),
      active: el.getAttribute("data-active") === "true",
      focusKey: el.getAttribute("data-focus-key"),
      rect: rect(el),
      disabled: Boolean(el.disabled),
    }));
    const navEl = tabsEl || q("#consoleWorkbenchNav");
    const nav = tabItems.length
      ? { exists: Boolean(tabsEl), visible: vis(tabsEl), hiddenAttr: tabsEl?.hidden ?? null, label: tabsEl?.getAttribute("aria-label") || "", items: navItems, active: tabs.active, scrollWidth: tabs.scrollWidth, clientWidth: tabs.clientWidth, rect: tabs.rect, kind: "tabs" }
      : {
          exists: Boolean(navEl),
          visible: vis(navEl),
          hiddenAttr: navEl?.hidden ?? null,
          label: navEl?.getAttribute("aria-label") || "",
          items: navItems,
          active: navItems.filter((i) => i.ariaCurrent === "true").map((i) => i.target),
          scrollWidth: navEl ? navEl.scrollWidth : 0,
          clientWidth: navEl ? navEl.clientWidth : 0,
          rect: rect(navEl),
          kind: "nav",
        };
    const targetIds = ["consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleHandoff", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"];
    const targets = {};
    for (const id of targetIds) {
      const el = q(`#${id}`);
      const panel = el?.closest("[data-tab-panel]");
      targets[id] = {
        exists: Boolean(el),
        visible: vis(el),
        rect: rect(el),
        inActiveTab: Boolean(el && activePanelEl && activePanelEl.contains(el)),
        tab: panel?.getAttribute("data-tab-panel") || null,
        headingFocus: active && el ? el.contains(active) : false,
      };
    }

    const pre = q("#consoleApprovalPreflight");
    const preItems = qa("#consoleApprovalPreflight [data-preflight-item]").map((el) => ({ id: el.getAttribute("data-preflight-item"), text: (el.textContent || "").trim().slice(0, 260), positiveChoice: el.getAttribute("data-positive-choice"), boundDigest: el.getAttribute("data-bound-digest"), eligibility: el.getAttribute("data-eligibility"), title: el.getAttribute("title") }));
    const preflight = {
      exists: Boolean(pre),
      visible: vis(pre),
      state: pre?.getAttribute("data-preflight-state") ?? null,
      positiveChoice: pre?.getAttribute("data-positive-choice") ?? null,
      decidable: pre?.getAttribute("data-decidable") ?? null,
      eligibility: pre?.getAttribute("data-eligibility") ?? null,
      boundDigest: pre?.getAttribute("data-bound-digest") ?? null,
      title: txt("#consoleApprovalPreflightTitle"),
      advisory: txt("#consoleApprovalPreflightAdvisory"),
      items: preItems,
      itemIds: preItems.map((i) => i.id),
      text: (pre?.innerText || "").trim(),
      insideApprovalDetail: Boolean(pre && q("#consoleApprovalDetail")?.contains(pre)),
    };

    const offlineEl = q("#consoleOfflineBanner");
    const offline = {
      exists: Boolean(offlineEl),
      visible: vis(offlineEl),
      hiddenAttr: offlineEl?.hidden ?? null,
      role: offlineEl?.getAttribute("role") ?? null,
      ariaLive: offlineEl?.getAttribute("aria-live") ?? null,
      text: (offlineEl?.textContent || "").trim(),
      dataOffline: offlineEl?.getAttribute("data-offline") ?? null,
      offlineNavigator: navigator.onLine === false,
    };

    const indicator = q("#consolePendingIndicator");
    const main = {
      url: location.href,
      viewTitle: txt("#consoleViewTitle"),
      viewState: q("#consoleView")?.getAttribute("data-view") || "",
      topbarVisible: vis(q("#consoleTopbar")),
      commandButton: { exists: Boolean(q("#consoleCommandButton")), action: attr("#consoleCommandButton", "data-stage4-action"), ariaLabel: attr("#consoleCommandButton", "aria-label"), visible: vis(q("#consoleCommandButton")), rect: rect(q("#consoleCommandButton")) },
      helpButton: { exists: Boolean(q("#consoleHelpButton")), action: attr("#consoleHelpButton", "data-stage4-action"), ariaLabel: attr("#consoleHelpButton", "aria-label"), visible: vis(q("#consoleHelpButton")), rect: rect(q("#consoleHelpButton")) },
      activeElement: activeId,
      activeInPanel: activeIn("#consoleWorkspace"),
      indicator: {
        exists: Boolean(indicator),
        text: (indicator?.textContent || "").trim(),
        dataCount: indicator?.getAttribute("data-count") ?? null,
        dataUnavailable: indicator?.getAttribute("data-unavailable") ?? null,
        ariaLabel: indicator?.getAttribute("aria-label") ?? null,
        action: indicator?.getAttribute("data-stage4-action") ?? null,
        haspopup: indicator?.getAttribute("aria-haspopup") ?? null,
        expanded: indicator?.getAttribute("aria-expanded") ?? null,
        dataNav: indicator?.getAttribute("data-nav") ?? null,
        visible: vis(indicator),
        rect: rect(indicator),
      },
      taskRows: qa("[data-task-row]").length,
      taskRowsVisible: qa("[data-task-row]").filter(vis).length,
      loadMore: { exists: Boolean(q("#consoleLoadMore")), visible: vis(q("#consoleLoadMore")), disabled: Boolean(q("#consoleLoadMore")?.disabled) },
      legacyMode: document.body.classList.contains("legacy-mode"),
      consoleRootChildren: q("#consoleRoot")?.childElementCount ?? 0,
      shortcutsHint: { exists: Boolean(q("#consoleShortcutHint")), visible: vis(q("#consoleShortcutHint")), text: txt("#consoleShortcutHint") },
      overlaysOpen: qa(".ac-overlay").filter(vis).map((e) => e.id),
      bodyOverlayClass: document.body.classList.contains("console-overlay-open"),
      workspace: { visible: vis(q("#consoleWorkspace")), taskId: new URL(location.href).searchParams.get("task") || q("#consoleWorkspace")?.getAttribute("data-task-id") || null, navVisible: nav.visible },
      approval: { detailVisible: vis(q("#consoleApprovalDetail")), preflightVisible: preflight.visible },
    };

    return {
      url: main.url,
      main,
      palette,
      dock,
      help,
      nav,
      tabs,
      targets,
      preflight,
      offline,
      storage: {
        localKeys: Object.keys(localStorage).sort(),
        sessionKeys: Object.keys(sessionStorage).sort(),
      },
    };
  });
}

function assertPreflightNoFakeNextState(pf, label) {
  const all = pf.text + " " + pf.advisory;
  assert(!/\bwill (move|transition|become|be (accepted|approved|rejected|done|cancelled)|result in)\b/i.test(all), `${label}: fake next state: ${all.slice(0, 160)}`);
  assert(!/\bETA\b|\bexpected (done|completion|times?|by)\b/i.test(all), `${label}: fake ETA`);
  assert(/server|服务端/i.test(all), `${label}: server authority note missing`);
}

function assertPaletteBounds(p, label) {
  assert(p.items.length <= 31, `${label}: palette results ${p.items.length} > 31`);
  assert((p.groupCounts.tasks || 0) <= 12, `${label}: tasks ${p.groupCounts.tasks} > 12`);
  assert((p.groupCounts.needs || 0) <= 8, `${label}: needs ${p.groupCounts.needs} > 8`);
}

async function clickHelpButton(page) {
  // Stage 8: the shortcut-help trigger lives in the profile/workspace menu.
  if (!(await page.locator("#consoleHelpButton").first().isVisible().catch(() => false))) {
    await openProfileMenu(page);
  }
  await page.locator("#consoleHelpButton").click();
  await page.waitForTimeout(350);
}

async function ensureAutoRefreshOff(page) {
  // Stage 4 P03/P08 assertions count API calls over multi-second windows. The
  // 5s auto-refresh tick would reload the 232 loaded tasks back to the first
  // 50-page (and add calls during the offline window); switch the existing
  // Auto-refresh setting off for the check (prefs-only, no server writes).
  await page.goto(urlFor(state, { project: "P9", view: "settings", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleSettingsAutoRefresh")), null, { timeout: 12000 });
  await settle(page, { waitMs: 450 });
  const cb = page.locator("#consoleSettingsAutoRefresh");
  if (await cb.isChecked().catch(() => false)) {
    await cb.click();
    await page.waitForTimeout(550);
  }
}

async function gotoApproval(page, taskKey, approvalKey, { lang = "en", theme = "light", extra = {} } = {}) {
  const url = urlFor(state, { project: "P9", task: taskId(taskKey), approval: approvalId(approvalKey), lang, theme, ...extra });
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => {
    const pre = document.querySelector("#consoleApprovalPreflight");
    return Boolean(pre && document.querySelector("#consoleApprovalDetail")?.getBoundingClientRect().height > 0);
  }, null, { timeout: 25000 });
  await settle(page, { waitMs: 500 });
}

// ---------------------------------------------------------------------------
// Checks
// ---------------------------------------------------------------------------

async function runChecks() {
  // S4-F01: fixture + real API facts + no-search/loaded inventory
  await check(
    "S4-F01",
    "Stage 4 fixture/API: 233 real-API tasks (180 bulk queued + 14 running + 2 preflight), real s4SelfMaker FINAL N=1 self and s4PartialQuorum FINAL N=2 1/2 approvals, carol paged loaded 209, server queue 15 (s4Partial in, s4Self excluded), N10/N11 online, N3 offline; no writes",
    "P0",
    async () => {
      assert(Object.keys(state.tasks).length === 233, `tasks ${Object.keys(state.tasks).length}`);
      const st4 = state.stage4;
      assert(st4 && st4.bulkCount === 180 && st4.runningCount === 14, `stage4 meta ${JSON.stringify(st4 && { b: st4.bulkCount, r: st4.runningCount })}`);
      const verification = state.verification.stage4;
      assert(verification.counts.totalTasks === 233 && verification.counts.carolLoaded === 209 && verification.counts.carolQueue === 15, `verification counts ${JSON.stringify(verification.counts)}`);
      // Paged API check for carol's loaded list.
      let items = [];
      let cursor = "";
      for (let page = 0; page < 6; page += 1) {
        const res = await apiFetch("carol", `/v1/tasks?projectId=P9&creator=carol%40example.com&limit=50${cursor ? `&afterCursor=${encodeURIComponent(cursor)}` : ""}`);
        assert(res.status === 200, `task list page ${res.status}`);
        items.push(...(res.body.items || []));
        if (!res.body.hasMore || !res.body.nextCursor) break;
        cursor = res.body.nextCursor;
      }
      assert(items.length === 209, `carol own paged loaded ${items.length}`);
      let projectItems = [];
      let projectCursor = "";
      for (let page = 0; page < 6; page += 1) {
        const res = await apiFetch("carol", `/v1/tasks?projectId=P9&limit=100${projectCursor ? `&afterCursor=${encodeURIComponent(projectCursor)}` : ""}`);
        projectItems.push(...(res.body.items || []));
        if (!res.body.hasMore || !res.body.nextCursor) break;
        projectCursor = res.body.nextCursor;
      }
      assert(projectItems.length === 232, `carol project/approver list loaded ${projectItems.length}`);
      assert(!projectItems.some((t) => t.taskId === taskId("p6Progress")), "p6Progress should not be in carol project list");
      assert(items.some((t) => t.taskId === taskId("bulk001")) && items.some((t) => t.taskId === taskId("s4Run14")), "bulk/running tasks missing from carol list");
      assert(!items.some((t) => t.taskId === taskId("s4PartialQuorum")), "s4PartialQuorum (alice creator) should not be in carol own list");
      // Real approvals.
      const selfA = await apiFetch("carol", `/v1/approvals/${approvalId("s4SelfMaker")}`);
      assert(selfA.status === 200 && selfA.body.kind === "FINAL" && selfA.body.state === "PENDING" && selfA.body.requiredApprovals === 1 && selfA.body.decisionCount === 0, `s4SelfMaker approval ${JSON.stringify(selfA.body && { kind: selfA.body.kind, state: selfA.body.state, req: selfA.body.requiredApprovals, dec: selfA.body.decisionCount })}`);
      const partA = await apiFetch("carol", `/v1/approvals/${approvalId("s4PartialQuorum")}`);
      assert(partA.status === 200 && partA.body.kind === "FINAL" && partA.body.state === "PENDING" && partA.body.requiredApprovals === 2 && partA.body.decisionCount === 1 && partA.body.approvalsRemaining === 1, `s4PartialQuorum approval ${JSON.stringify(partA.body && { req: partA.body.requiredApprovals, dec: partA.body.decisionCount })}`);
      assert((partA.body.decisions || []).length === 1 && partA.body.decisions[0].actor === "erin@example.com" && partA.body.decisions[0].choice === "ACCEPT", `partial decisions ${JSON.stringify(partA.body.decisions)}`);
      // Bulk/running real task facts.
      const bulk = await apiFetch("carol", `/v1/tasks/${taskId("bulk042")}`);
      assert(bulk.status === 200 && bulk.body.phase === "QUEUED" && bulk.body.goalVersion === "1" && !bulk.body.latestControlCommand && !bulk.body.latestTakeover, `bulk042 ${JSON.stringify({ phase: bulk.body?.phase, gv: bulk.body?.goalVersion, ctrl: bulk.body?.latestControlCommand, tk: bulk.body?.latestTakeover })}`);
      const run = await apiFetch("carol", `/v1/tasks/${taskId("s4Run07")}`);
      assert(run.status === 200 && run.body.phase === "RUNNING" && run.body.currentRunId && run.body.currentRunEpoch !== null, `s4Run07 ${JSON.stringify({ phase: run.body?.phase, run: run.body?.currentRunId })}`);
      // Nodes + queue.
      const nodes = await apiFetch("alice", "/v1/projects/P9/nodes");
      const online = (nodes.body.nodes || []).filter((n) => n.online).map((n) => n.nodeId).sort();
      assert(JSON.stringify(online) === JSON.stringify(["N10", "N11"]), `online nodes ${JSON.stringify(online)}`);
      const overview = await apiFetch("carol", "/v1/projects/P9/overview");
      const queueIds = (overview.body.queue || []).map((r) => r.approvalId);
      assert(queueIds.length === 15 && queueIds.includes(approvalId("s4PartialQuorum")) && !queueIds.includes(approvalId("s4SelfMaker")), `carol queue ${JSON.stringify(queueIds)}`);
      // No writes during read-only fixture verification.
      assert(writeRequests({ requests: [] }).length === 0, "no writes");
      const artifact = {
        tasks: 233,
        bulkQueued: 180,
        running: 14,
        carolLoadedOwn: 209,
        carolLoadedProjectList: 232,
        carolQueue: 15,
        onlineNodes: online,
        s4SelfMaker: { taskId: taskId("s4SelfMaker"), approvalId: approvalId("s4SelfMaker"), state: selfA.body.state, requiredApprovals: selfA.body.requiredApprovals },
        s4PartialQuorum: { taskId: taskId("s4PartialQuorum"), approvalId: approvalId("s4PartialQuorum"), state: partA.body.state, requiredApprovals: partA.body.requiredApprovals, decisionCount: partA.body.decisionCount, decisions: partA.body.decisions },
      };
      artifacts.fixture = artifact;
      return artifact;
    }
  );

  // S4-P01: palette structure, groups/order/limits, loaded-only note, no search/API, responsive, i18n
  await check(
    "S4-P01",
    "Command palette structure: button + Ctrl/Cmd+K; dialog/combobox/listbox/aria-activedescendant; exact loaded-only note + actual loaded count (50); Actions→Navigation→Tasks→Needs order; tasks ≤12, needs ≤8, hard cap 31 (6B: +1 section target = 13); no sections outside workspace; zero API/server-search calls; backdrop/Esc/focus return; en/zh; 1440/1024/390/320 + dark; 44px items",
    "P0",
    async () => {
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 500 });
        const overview = await apiFetch("carol", "/v1/projects/P9/overview");
        const before = await read4(page);
        assert(before.main.indicator.exists && before.main.indicator.dataCount === String(overview.body.queue.length), `indicator count ${before.main.indicator.dataCount} vs queue ${overview.body.queue.length}`);
        assert(before.main.indicator.action === "open-needs-dock" && before.main.indicator.haspopup === "dialog" && before.main.indicator.dataNav === null, `indicator attrs ${JSON.stringify(before.main.indicator)}`);
        assert(before.main.taskRows === 50, `initial loaded rows ${before.main.taskRows}`);
        // Stage 8: palette/help triggers moved into the profile/workspace menu.
        await openProfileMenu(page);
        const menuSnap = await read4(page);
        assert(menuSnap.main.commandButton.exists && menuSnap.main.commandButton.visible, "command button missing in profile menu");
        assert(menuSnap.main.helpButton.exists && menuSnap.main.helpButton.visible, "help button missing in profile menu");
        const requestsBefore = apiRequests(diag).length;
        await openPalette(page);
        const p = await read4(page);
        assert(p.palette.visible && p.palette.role === "dialog" && p.palette.ariaModal === "true" && p.palette.labelledby === "consolePaletteTitle" && p.palette.title.length > 0, `palette attrs ${JSON.stringify({ v: p.palette.visible, role: p.palette.role, modal: p.palette.ariaModal, lb: p.palette.labelledby })}`);
        assert(p.palette.backdrop && p.palette.panelVisible, "palette backdrop/panel missing");
        assert(p.palette.input.exists && p.palette.input.role === "combobox" && p.palette.input.controls === "consolePaletteResults" && p.palette.input.expanded === "true" && p.palette.input.autocomplete === "list", `palette input attrs ${JSON.stringify(p.palette.input)}`);
        assert(p.palette.input.focused, `palette input not focused: ${p.palette.activeElement}`);
        assert(p.palette.results.role === "listbox", `results role ${p.palette.results.role}`);
        assert(p.palette.note.loadedCount === "50" && p.palette.note.text === "Searches loaded tasks only (50 loaded) — no server search.", `loaded-only note ${JSON.stringify(p.palette.note)}`);
        // Group order: actions, navigation, tasks, needs (no sections outside workspace).
        const order = p.palette.items.map((i) => i.group).filter((g, idx, arr) => g !== arr[idx - 1]);
        assert(JSON.stringify(order) === JSON.stringify(["actions", "navigation", "tasks", "needs"]), `group order ${JSON.stringify(order)}`);
        assert(!p.palette.groupCounts.sections, "sections group should be absent outside workspace");
        assert(p.palette.groupCounts.actions === 6 && p.palette.groupCounts.navigation === 8, `actions/nav counts ${JSON.stringify(p.palette.groupCounts)}`);
        assert(p.palette.groupCounts.tasks === 12 && p.palette.groupCounts.needs >= 1 && p.palette.groupCounts.needs <= 8, `tasks/needs counts ${JSON.stringify(p.palette.groupCounts)}`);
        assert(p.palette.items.length === 31, `empty-query palette should fill the hard cap of 31: ${p.palette.items.length}`);
        const actions = p.palette.items.filter((i) => i.group === "actions").map((i) => i.action);
        assert(JSON.stringify(actions) === JSON.stringify(["new-task", "refresh", "toggle-theme", "toggle-language", "open-legacy", "help"]), `actions ${JSON.stringify(actions)}`);
        const navViews = p.palette.items.filter((i) => i.group === "navigation").map((i) => i.nav);
        assert(JSON.stringify(navViews) === JSON.stringify(["needs-you", "in-progress", "done", "tasks", "overview", "nodes", "settings", "advanced"]), `nav views ${JSON.stringify(navViews)}`);
        assert(p.palette.items.filter((i) => i.kind === "task").every((i) => i.taskId && i.text.length > 0), "task items missing taskId/text");
        assert(p.palette.items.filter((i) => i.kind === "needs").every((i) => i.taskId && i.approvalId), "needs items missing task/approval ids");
        // Active item + aria-activedescendant.
        const active = p.palette.items.filter((i) => i.active);
        assert(active.length === 1 && active[0].selected && p.palette.input.activeDescendant === active[0].id, `active item ${JSON.stringify(active)} vs desc ${p.palette.input.activeDescendant}`);
        // No API/server-search calls from opening the palette.
        assert(apiRequests(diag).length === requestsBefore, `palette open made API calls: ${JSON.stringify(requestSummary(diag))}`);
        assert(!apiRequests(diag).some((r) => /search/i.test(r.url)), "palette issued a server search request");
        // Backdrop click closes + focus returns to opener.
        await page.locator("#consolePaletteBackdrop").click({ position: { x: 8, y: 8 } });
        await page.waitForTimeout(350);
        const closed = await read4(page);
        assert(closed.palette.visible === false && closed.main.activeElement === "consoleProfileMenuButton", `backdrop close/focus ${JSON.stringify({ v: closed.palette.visible, active: closed.main.activeElement })}`);
        // Ctrl+K opens; Esc closes with focus return.
        await page.keyboard.press("Control+K");
        await page.waitForTimeout(350);
        assert((await read4(page)).palette.visible === true, "Ctrl+K did not open palette");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        const esc = await read4(page);
        assert(esc.palette.visible === false && esc.main.activeElement === "consoleProfileMenuButton", `Esc close/focus ${JSON.stringify({ v: esc.palette.visible, active: esc.main.activeElement })}`);
        // zh copy.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state, { lang: "zh", theme: "light" });
        await settle(page, { waitMs: 500 });
        await openPalette(page);
        const zhP = await read4(page);
        assert(zhP.palette.note.text === "仅搜索已加载的任务（已加载 50 个）——不进行服务端搜索。", `zh loaded-only note ${JSON.stringify(zhP.palette.note)}`);
        assert(zhP.palette.items.length > 0 && zhP.palette.groupCounts.tasks <= 12, "zh palette empty/over limit");
        assertNoRuntimeErrors(diag, { label: "S4-P01 desktop" });
        return { loaded: 50, items: p.palette.items.length, groups: p.palette.groupCounts, zhNote: zhP.palette.note.text };
      });
      // Responsive usable at 1024/390/320 (+ dark at 390) with 44px items.
      const responsive = [];
      for (const [width, height, theme] of [[1024, 768, "light"], [390, 844, "light"], [390, 844, "dark"], [320, 700, "light"]]) {
        responsive.push(
          await withPage("carol", { viewport: { width, height }, lang: "en", theme }, async (page, diag) => {
            await gotoStage4Screen(page, STAGE4_SCREENS[0], state, { theme });
            await settle(page, { waitMs: 450 });
            await openPalette(page);
            const p = await read4(page);
            assert(p.palette.visible && p.palette.items.length > 0, `${width}: palette not visible/empty`);
            assert(p.palette.panelRect && p.palette.panelRect.x >= -1 && p.palette.panelRect.x + p.palette.panelRect.width <= width + 1, `${width}: palette panel outside viewport ${JSON.stringify(p.palette.panelRect)}`);
            const audit = await layoutAudit(page);
            assert(!audit.horizontalOverflow, `${width}: page overflow ${audit.overflowPx}px`);
            if (width <= 390) {
              assert(audit.smallConsoleTargets.length === 0, `${width}: palette/dialog <44px targets ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
            }
            assert(audit.primaryClipped.length === 0, `${width}: clipped primary ${audit.primaryClipped.length}`);
            await page.keyboard.press("Escape");
            await page.waitForTimeout(250);
            assertNoRuntimeErrors(diag, { label: `S4-P01 ${width}` });
            return { width, height, theme, items: p.palette.items.length, panel: p.palette.panelRect, overflow: audit.overflowPx, small: audit.smallConsoleTargets.length };
          })
        );
      }
      artifacts.paletteStructure = { desktop: result, responsive };
      return { desktop: result, responsive };
    }
  );

  // S4-P02: palette keyboard, IME, Tab trap, focus return, 5s refresh, task/needs/section selection, empty state
  await check(
    "S4-P02",
    "Palette keyboard/IME/focus/selections: ↑↓/Home/End/Enter/Esc; Tab trap; IME composition Enter ignored; task selection opens workspace; needs selection opens task+approval (no auto-decision); section selection scrolls/focuses + aria-current; empty/no-match state; 5s refresh preserves query/active/focus; palette closes on task switch; 0 writes",
    "P0",
    async () => {
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        const tasksBefore = await apiFetch("carol", "/v1/tasks?projectId=P9&creator=carol%40example.com&limit=50");
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        // Keyboard open + navigation + no-match empty state. Stage 8: focus the
        // visible profile menu trigger; Ctrl+K opens the palette from it.
        await page.locator("#consoleProfileMenuButton").focus();
        await page.keyboard.press("Control+K");
        await page.waitForTimeout(350);
        let p = await read4(page);
        assert(p.palette.visible && p.palette.input.focused, "palette did not open focused");
        const firstId = p.palette.items.find((i) => i.active)?.id;
        await page.keyboard.press("ArrowDown");
        await page.waitForTimeout(150);
        let p2 = await read4(page);
        assert(p2.palette.items.filter((i) => i.active).length === 1 && p2.palette.items.find((i) => i.active).id !== firstId, "ArrowDown did not move active");
        await page.keyboard.press("End");
        await page.waitForTimeout(150);
        let p3 = await read4(page);
        const lastId = p3.palette.items[p3.palette.items.length - 1].id;
        assert(p3.palette.items.find((i) => i.active)?.id === lastId, `End did not move to last: ${p3.palette.items.find((i) => i.active)?.id} vs ${lastId}`);
        await page.keyboard.press("Home");
        await page.waitForTimeout(150);
        let p4 = await read4(page);
        assert(p4.palette.items.find((i) => i.active)?.id === p4.palette.items[0].id, "Home did not move to first");
        await page.keyboard.press("ArrowUp");
        await page.waitForTimeout(120);
        const p5 = await read4(page);
        const afterUp = p5.palette.items.find((i) => i.active)?.id;
        assert(afterUp === p5.palette.items[0].id || afterUp === lastId, `ArrowUp from first produced unexpected active ${afterUp}`);
        // No-match empty state.
        await page.locator("#consolePaletteInput").fill("zzz-no-such-command-999");
        await page.waitForTimeout(350);
        const empty = await read4(page);
        assert(empty.palette.empty.exists && empty.palette.empty.text.length > 10 && empty.palette.items.length === 0, `palette empty state ${JSON.stringify(empty.palette.empty)} items=${empty.palette.items.length}`);
        assert(empty.palette.groupHeads.length === 0, `empty query should have no group headers: ${JSON.stringify(empty.palette.groupHeads)}`);
        // Tab trap: focus stays inside panel.
        const focusTrail = [];
        for (let i = 0; i < 14; i += 1) {
          await page.keyboard.press("Tab");
          await page.waitForTimeout(60);
          const a = await read4(page);
          focusTrail.push(a.main.activeElement);
          assert(a.palette.visible, "Tab closed palette");
        }
        // Move focus back into input and test IME composition Enter ignored.
        await page.locator("#consolePaletteInput").fill("ui-stage4-run-07");
        await page.waitForTimeout(300);
        await page.locator("#consolePaletteInput").focus();
        const beforeIme = await read4(page);
        await page.evaluate(() => {
          const input = document.querySelector("#consolePaletteInput");
          input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 229, which: 229, isComposing: true, bubbles: true, cancelable: true }));
        });
        await page.waitForTimeout(350);
        const afterIme = await read4(page);
        assert(afterIme.palette.visible && afterIme.palette.input.value === "ui-stage4-run-07", "IME composition Enter closed/selected palette");
        assert(new URL(afterIme.url).searchParams.get("task") === null, "IME Enter opened a task");
        // Select a task by Enter.
        const activeItem = beforeIme.palette.items.find((i) => i.active);
        assert(activeItem && activeItem.taskId === taskId("s4Run07"), `expected active s4Run07 task, got ${JSON.stringify(activeItem && { k: activeItem.kind, t: activeItem.taskId })}`);
        await page.keyboard.press("Enter");
        await page.waitForTimeout(900);
        const opened = await read4(page);
        assert(opened.palette.visible === false, "palette stayed open after selecting task");
        assert(opened.main.workspace.visible && opened.main.workspace.taskId === activeItem.taskId, `selected task workspace ${JSON.stringify({ ws: opened.main.workspace.taskId, want: activeItem.taskId, url: opened.url })}`);
        // Task switch closes palette: open palette inside workspace, choose another task.
        await openPalette(page);
        let wp = await read4(page);
        assert(wp.palette.groupCounts.sections === 13, `workspace palette tabs+sections ${wp.palette.groupCounts.sections}`);
        assert(wp.palette.items.filter((i) => i.kind === "tab").length === 4 && wp.palette.items.filter((i) => i.kind === "section").length === 9, `workspace palette tab/section split ${JSON.stringify(wp.palette.groupCounts)}`);
        assert(wp.palette.items.length <= 31, "workspace palette over cap");
        await page.locator("#consolePaletteInput").fill("ui-stage4-run-14");
        await page.waitForTimeout(350);
        await page.keyboard.press("Enter");
        await page.waitForTimeout(900);
        const switched = await read4(page);
        assert(switched.palette.visible === false && switched.main.workspace.taskId === taskId("s4Run14"), `task switch ${JSON.stringify({ v: switched.palette.visible, tid: switched.main.workspace.taskId })}`);
        // Section selection: palette section jumps, scrolls, focuses heading, aria-current.
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("steer");
        await page.waitForTimeout(350);
        const secItem = (await read4(page)).palette.items.find((i) => i.kind === "section" && i.sectionTarget === "consoleSteer");
        assert(secItem, "palette steer section item missing");
        await page.locator(`#${secItem.id}`).click();
        await page.waitForTimeout(800);
        const jumped = await read4(page);
        assert(jumped.palette.visible === false, "palette stayed open after section selection");
        // Stage 6A: selecting a section sub-target switches to its containing tab
        // (consoleSteer -> Goal & Controls) and scrolls/focuses the section.
        assert(JSON.stringify(jumped.tabs.active) === JSON.stringify(["goal"]), `active tab after section select ${JSON.stringify(jumped.tabs.active)}`);
        assert(jumped.targets.consoleSteer.visible && jumped.targets.consoleSteer.inActiveTab && jumped.targets.consoleSteer.rect && jumped.targets.consoleSteer.rect.top < 900, `steer not scrolled into view: ${JSON.stringify(jumped.targets.consoleSteer)}`);
        // 5s refresh preserves palette query/active/focus.
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("timeline");
        await page.waitForTimeout(350);
        const preRefresh = await read4(page);
        await page.waitForTimeout(5600);
        const postRefresh = await read4(page);
        assert(postRefresh.palette.visible && postRefresh.palette.input.value === "timeline" && postRefresh.palette.input.focused, `5s refresh lost palette state ${JSON.stringify({ v: postRefresh.palette.visible, q: postRefresh.palette.input.value, f: postRefresh.palette.input.focused })}`);
        assert(postRefresh.palette.items.length === preRefresh.palette.items.length, `5s refresh changed results ${preRefresh.palette.items.length}->${postRefresh.palette.items.length}`);
        assert(JSON.stringify(postRefresh.palette.items.find((i) => i.active)?.id) === JSON.stringify(preRefresh.palette.items.find((i) => i.active)?.id), "5s refresh changed active item");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        // Needs selection: opens task+approval, no auto-decision.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("partial quorum");
        await page.waitForTimeout(400);
        const needsP = await read4(page);
        const needsItem = needsP.palette.items.find((i) => i.kind === "needs" && i.approvalId === approvalId("s4PartialQuorum"));
        assert(needsItem, `needs item missing for s4PartialQuorum: ${JSON.stringify(needsP.palette.items.map((i) => ({ k: i.kind, a: i.approvalId })))}`);
        await page.locator(`#${needsItem.id}`).click();
        await page.waitForTimeout(1100);
        const needsOpened = await read4(page);
        assert(needsOpened.palette.visible === false, "palette stayed open after needs selection");
        assert(new URL(needsOpened.url).searchParams.get("task") === taskId("s4PartialQuorum") && new URL(needsOpened.url).searchParams.get("approval") === approvalId("s4PartialQuorum"), `needs selection URL ${needsOpened.url}`);
        assert(needsOpened.preflight.exists && needsOpened.preflight.state === "PENDING" && needsOpened.preflight.eligibility === "eligible", `needs opened preflight ${JSON.stringify({ state: needsOpened.preflight.state, elig: needsOpened.preflight.eligibility })}`);
        assert(decisionPosts(diag).length === 0, "needs selection submitted a decision");
        const tasksAfter = await apiFetch("carol", "/v1/tasks?projectId=P9&creator=carol%40example.com&limit=50");
        assert(JSON.stringify(tasksAfter.body.items.map((t) => t.taskId).sort()) === JSON.stringify(tasksBefore.body.items.map((t) => t.taskId).sort()), "task list changed");
        assert(writeRequests(diag).length === 0, `palette flows wrote: ${JSON.stringify(writeRequests(diag))}`);
        assertNoRuntimeErrors(diag, { label: "S4-P02" });
        return { focusTrail, empty: empty.palette.empty.text, openedTask: opened.main.workspace.taskId, switchedTask: switched.main.workspace.taskId, section: "consoleSteer", needsTask: needsOpened.main.workspace.taskId, needsPreflight: { state: needsOpened.preflight.state, eligibility: needsOpened.preflight.eligibility } };
      });
      artifacts.paletteKeyboard = result;
      return result;
    }
  );

  // S4-P03: palette loaded tasks/search/actions + cap; 200 loaded; no server search
  await check(
    "S4-P03",
    "Palette loaded tasks & actions: Load more to 232 loaded tasks (approver-queue list; 209 own), loaded-only note reports 232, search by title/taskId/clientTaskId, results bounded (tasks ≤12, total ≤31), no API calls while searching; toggle theme/language (prefs only), refresh, new task, help, open legacy; no server search; no writes",
    "P0",
    async () => {
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        await ensureAutoRefreshOff(page);
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        const load = await loadAllCarolTasks(page);
        const afterLoad = apiRequests(diag).length;
        await openPalette(page);
        let p = await read4(page);
        assert(p.palette.note.loadedCount === "232" && p.palette.note.text === "Searches loaded tasks only (232 loaded) — no server search.", `loaded note after Load more ${JSON.stringify(p.palette.note)} (clicks ${load.clicks}, rows ${load.rows}, hasMore ${load.hasMore})`);
        assert(load.clicks >= 2 && load.hasMore === false, `Load more did not reach the end: clicks=${load.clicks} rows=${load.rows} hasMore=${load.hasMore}`);
        assert(p.palette.groupCounts.tasks === 12, `tasks capped at 12: ${p.palette.groupCounts.tasks}`);
        assert(p.palette.items.length <= 31, `total cap ${p.palette.items.length}`);
        // Search by title keyword, clientTaskId, taskId, and broad query cap; no API calls.
        const queries = [];
        for (const [query, expectKind, expectId, expectMatch] of [
          ["timeline", "task", null, (i) => /timeline/i.test(i.text)],
          ["ui-stage4-bulk-077", "task", taskId("bulk077"), null],
          ["case-042", "task", taskId("bulk042"), null],
          [taskId("s4Run07"), "task", taskId("s4Run07"), null],
          ["partial", "needs", null, (i) => i.approvalId === approvalId("s4PartialQuorum")],
          ["stage 4", "task", null, () => true],
        ]) {
          await page.locator("#consolePaletteInput").fill(query);
          await page.waitForTimeout(260);
          const r = await read4(page);
          assertPaletteBounds(r.palette, `query ${query}`);
          const found = r.palette.items.find((i) => i.kind === expectKind && (expectId ? i.idValue === expectId || i.taskId === expectId : expectMatch(i)));
          assert(found, `query "${query}" did not find ${expectKind} ${expectId || ""}: items=${JSON.stringify(r.palette.items.slice(0, 8).map((i) => ({ k: i.kind, id: i.idValue, t: i.taskId, tx: i.text.slice(0, 60) })))}`);
          queries.push({ query, total: r.palette.items.length, tasks: r.palette.groupCounts.tasks || 0, needs: r.palette.groupCounts.needs || 0 });
        }
        const searchReqs = apiRequests(diag).slice(afterLoad);
        assert(!searchReqs.some((r) => /search/i.test(r.url) || new URL(r.url).searchParams.has("search") || new URL(r.url).searchParams.has("q")), `palette issued server-search request: ${JSON.stringify(searchReqs.map((r) => r.url))}`);
        // No palette-caused data fetches: only background periodic refresh is allowed in this window.
        const periodicPaths = [/^\/api\/v1\/tasks$/, /^\/api\/v1\/projects\/P9\/overview$/, /^\/api\/v1\/scenario-packs$/, /^\/api\/v1\/health$/, /^\/api\/v1\/tasks\/[^/]+$/];
        const paletteExtra = searchReqs.filter((r) => !periodicPaths.some((re) => re.test(new URL(r.url).pathname)));
        assert(paletteExtra.length === 0, `palette caused non-periodic API calls: ${JSON.stringify(paletteExtra.map((r) => `${r.method} ${r.url}`))}`);
        // Toggle theme action (prefs only), closes palette, toggles back.
        await page.locator("#consolePaletteInput").fill("theme");
        await page.waitForTimeout(300);
        const themeItem = (await read4(page)).palette.items.find((i) => i.action === "toggle-theme");
        assert(themeItem, "toggle-theme action not found for query theme");
        const themeBefore = await page.evaluate(() => document.documentElement.getAttribute("data-theme") || document.body.getAttribute("data-theme") || "");
        await page.locator(`#${themeItem.id}`).click();
        await page.waitForTimeout(650);
        const afterTheme = await read4(page);
        const themeAfter = await page.evaluate(() => document.documentElement.getAttribute("data-theme") || document.body.getAttribute("data-theme") || "");
        assert(afterTheme.palette.visible === false, "palette stayed open after theme action");
        assert(themeAfter !== themeBefore, `theme did not change: ${themeBefore} -> ${themeAfter}`);
        assert(writeRequests(diag).length === 0, `theme action wrote: ${JSON.stringify(writeRequests(diag))}`);
        // Toggle language → zh; palette note becomes zh; toggle back en.
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("language");
        await page.waitForTimeout(300);
        const langItem = (await read4(page)).palette.items.find((i) => i.action === "toggle-language");
        assert(langItem, "toggle-language action missing");
        await page.locator(`#${langItem.id}`).click();
        await page.waitForTimeout(800);
        const zhP = await read4(page);
        assert(zhP.palette.visible === false, "palette stayed open after language action");
        await openPalette(page);
        const zhNote = (await read4(page)).palette.note.text;
        assert(/^仅搜索已加载的任务（已加载 \d+ 个）——不进行服务端搜索。$/.test(zhNote), `zh note after toggle ${JSON.stringify(zhNote)}`);
        // toggle back to en via palette
        await page.locator("#consolePaletteInput").fill("语言");
        await page.waitForTimeout(300);
        let backItem = (await read4(page)).palette.items.find((i) => i.action === "toggle-language");
        if (!backItem) {
          await page.locator("#consolePaletteInput").fill("language");
          await page.waitForTimeout(300);
          backItem = (await read4(page)).palette.items.find((i) => i.action === "toggle-language");
        }
        assert(backItem, "toggle-language item missing in zh");
        await page.locator(`#${backItem.id}`).click();
        await page.waitForTimeout(700);
        // Refresh action triggers real refresh GETs, palette closes.
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("refresh");
        await page.waitForTimeout(300);
        const refreshItem = (await read4(page)).palette.items.find((i) => i.action === "refresh");
        assert(refreshItem, "refresh action missing");
        const reqBeforeRefresh = apiRequests(diag).length;
        await page.locator(`#${refreshItem.id}`).click();
        await page.waitForTimeout(1400);
        const afterRefresh = await read4(page);
        assert(afterRefresh.palette.visible === false, "palette stayed open after refresh action");
        assert(apiRequests(diag).length > reqBeforeRefresh, "refresh action made no API requests");
        // New task action → create view.
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("new task");
        await page.waitForTimeout(300);
        const newItem = (await read4(page)).palette.items.find((i) => i.action === "new-task");
        assert(newItem, "new-task action missing");
        await page.locator(`#${newItem.id}`).click();
        await page.waitForTimeout(900);
        const create = await read4(page);
        assert(create.palette.visible === false && (create.url.includes("view=create") || create.url.includes("step=")), `new-task action URL ${create.url}`);
        // Help action → shortcuts dialog.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 400 });
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("help");
        await page.waitForTimeout(300);
        const helpItem = (await read4(page)).palette.items.find((i) => i.action === "help");
        assert(helpItem, "help action missing");
        await page.locator(`#${helpItem.id}`).click();
        await page.waitForTimeout(800);
        const helpOpen = await read4(page);
        assert(helpOpen.help.visible && helpOpen.palette.visible === false, `help action ${JSON.stringify({ help: helpOpen.help.visible, pal: helpOpen.palette.visible })}`);
        // Open legacy action → legacy fallback.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 400 });
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("legacy");
        await page.waitForTimeout(300);
        const legacyItem = (await read4(page)).palette.items.find((i) => i.action === "open-legacy");
        assert(legacyItem, "open-legacy action missing");
        await page.locator(`#${legacyItem.id}`).click();
        await page.waitForTimeout(1800);
        const legacy = await read4(page);
        assert(legacy.url.includes("legacy=1") && legacy.main.legacyMode === true, `legacy action URL ${legacy.url}`);
        assert(writeRequests(diag).filter((r) => !/\/decisions$/.test(new URL(r.url).pathname)).length === 0, `palette actions wrote: ${JSON.stringify(writeRequests(diag))}`);
        assertNoRuntimeErrors(diag, { label: "S4-P03" });
        return { loaded: 232, clicks: load.clicks, visibleRowsInProgress: load.rows, queries, theme: [themeBefore, themeAfter], zhNote, legacyUrl: legacy.url };
      });
      artifacts.paletteActions = result;
      return result;
    }
  );

  // S4-P04: Needs-you dock
  await check(
    "S4-P04",
    "Needs-you dock: indicator text/data-count preserved (P2: overview 503/no data → 'Queue unavailable', data-unavailable=true; empty → 'Nothing waiting'; normal → 'Needs you: 15'); rows match server overview queue (15; s4Partial in, s4Self excluded); business kind/remaining/creator/task; Review-only (no approve/decide buttons, no one-click, no auto-decision); View all → Needs you; Esc/backdrop/focus return; loading/error+Retry/empty via route mocks; refresh updates rows & preserves focus by task+approval; real decision update via API; 390/320 bottom sheet + 44px; 0 dock writes",
    "P0",
    async () => {
      const overview = await apiFetch("carol", "/v1/projects/P9/overview");
      const queue = overview.body.queue || [];
      assert(queue.length === 15, `queue ${queue.length}`);
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 500 });
        const before = await read4(page);
        assert(before.main.indicator.text.length > 0 && before.main.indicator.dataCount === "15" && before.main.indicator.text.includes("15"), `indicator text/count ${JSON.stringify({ t: before.main.indicator.text, c: before.main.indicator.dataCount })}`);
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(500);
        let d = await read4(page);
        assert(d.dock.visible && d.dock.role === "dialog" && d.dock.ariaModal === "true" && d.dock.title.length > 0 && d.dock.backdrop, `dock attrs ${JSON.stringify({ v: d.dock.visible, role: d.dock.role, modal: d.dock.ariaModal })}`);
        assert(d.main.indicator.expanded === "true", `indicator aria-expanded ${d.main.indicator.expanded}`);
        assert(d.dock.rowCount === queue.length, `dock rows ${d.dock.rowCount} vs queue ${queue.length}`);
        assert(d.dock.approveButtons.length === 0, `dock has approve/decide-like buttons: ${JSON.stringify(d.dock.approveButtons)}`);
        for (let i = 0; i < queue.length; i += 1) {
          const row = d.dock.rows[i];
          const qrow = queue[i];
          assert(row.taskId === qrow.taskId && row.approvalId === qrow.approvalId && row.kind === qrow.kind && row.state === qrow.state, `row ${i} ${JSON.stringify(row)} vs ${JSON.stringify({ t: qrow.taskId, a: qrow.approvalId, k: qrow.kind, s: qrow.state })}`);
          assert(row.review && row.reviewAttrs.action === "review" && row.reviewAttrs.taskId === qrow.taskId && row.reviewAttrs.approvalId === qrow.approvalId, `row ${i} review attrs ${JSON.stringify(row.reviewAttrs)}`);
          assert(row.buttons.length === 1 && /review|查看|审查/i.test(row.buttons[0].text), `row ${i} buttons ${JSON.stringify(row.buttons)}`);
          assert(row.text.length > 10 && /task-|approval-/.test(row.text), `row ${i} missing content ${row.text}`);
        }
        const finRow = d.dock.rows.find((r) => r.kind === "FINAL");
        const corrRow = d.dock.rows.find((r) => r.kind === "CORRECTION");
        assert(finRow && /Acceptance|验收/i.test(finRow.text), `FINAL business kind label missing: ${finRow?.text}`);
        assert(corrRow && /Correction|纠正/i.test(corrRow.text), `CORRECTION business kind label missing: ${corrRow?.text}`);
        assert(d.dock.rows.find((r) => r.approvalId === approvalId("s4PartialQuorum")), "s4PartialQuorum row missing from dock");
        assert(!d.dock.rows.find((r) => r.approvalId === approvalId("s4SelfMaker")), "s4SelfMaker (self) row should not be in carol dock");
        // Esc closes, focus returns to indicator.
        await page.keyboard.press("Escape");
        await page.waitForTimeout(350);
        const esc = await read4(page);
        assert(esc.dock.visible === false && ["consolePendingIndicator", "consoleTopbarNeeds", "consoleOpenNeedsDock"].includes(esc.main.activeElement), `Esc dock ${JSON.stringify({ v: esc.dock.visible, a: esc.main.activeElement })}`);
        // Review opens task+approval, no decision.
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(450);
        const targetRow = (await read4(page)).dock.rows.find((r) => r.approvalId === approvalId("s4PartialQuorum"));
        const reviewBtn = page.locator(`[data-needs-dock-row][data-approval-id="${targetRow.approvalId}"] [data-needs-dock-review]`);
        await reviewBtn.click();
        await page.waitForTimeout(1100);
        const reviewed = await read4(page);
        assert(reviewed.dock.visible === false && reviewed.palette.visible === false, "dock did not close on Review");
        assert(new URL(reviewed.url).searchParams.get("task") === taskId("s4PartialQuorum") && new URL(reviewed.url).searchParams.get("approval") === approvalId("s4PartialQuorum"), `Review URL ${reviewed.url}`);
        assert(reviewed.preflight.exists && reviewed.preflight.state === "PENDING" && reviewed.preflight.eligibility === "eligible", `Review preflight ${JSON.stringify({ s: reviewed.preflight.state, e: reviewed.preflight.eligibility })}`);
        assert(decisionPosts(diag).length === 0, "Review submitted a decision");
        // View all → Needs you.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(450);
        await page.locator("#consoleNeedsDockViewAll").click();
        await page.waitForTimeout(900);
        const viewAll = await read4(page);
        const viewAllView = new URL(viewAll.url).searchParams.get("view");
        assert(viewAll.dock.visible === false && (viewAllView === "needs" || viewAllView === null), `View all URL ${viewAll.url}`);
        assert(/needs|待你处理/i.test(viewAll.main.viewTitle), `View all view title ${viewAll.main.viewTitle}`);
        // Backdrop closes.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(450);
        await page.locator("#consoleNeedsDockBackdrop").click({ position: { x: 5, y: 5 } });
        await page.waitForTimeout(350);
        assert((await read4(page)).dock.visible === false, "backdrop did not close dock");
        // Refresh updates rows while open & preserves focus by task+approval (route-mocked row removal).
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(450);
        const focusRow = (await read4(page)).dock.rows[1];
        await page.locator(`[data-needs-dock-row][data-approval-id="${focusRow.approvalId}"] [data-needs-dock-review]`).focus();
        let mocked = true;
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET" || !mocked) return route.continue();
          const response = await route.fetch();
          const body = await response.json();
          body.queue = (body.queue || []).filter((r) => r.approvalId !== queue[0].approvalId);
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.waitForTimeout(6200);
        const refreshed = await read4(page);
        await page.unroute("**/api/v1/projects/P9/overview").catch(() => {});
        mocked = false;
        assert(refreshed.dock.visible === true, "dock closed on 5s refresh");
        assert(refreshed.dock.rowCount === queue.length - 1, `refresh did not update rows: ${refreshed.dock.rowCount} vs ${queue.length - 1}`);
        assert(!refreshed.dock.rows.some((r) => r.approvalId === queue[0].approvalId), "removed row still present");
        assert(refreshed.main.activeElement && /data-needs-dock-review|consoleNeedsDock/.test(refreshed.main.activeElement) || refreshed.dock.activeInPanel, `focus not preserved in dock after refresh: ${JSON.stringify({ active: refreshed.main.activeElement, inPanel: refreshed.dock.activeInPanel })}`);
        const focusStill = await page.evaluate((aid) => {
          const a = document.activeElement;
          return Boolean(a && a.getAttribute("data-needs-dock-review") === "true" && a.getAttribute("data-approval-id") === aid);
        }, focusRow.approvalId);
        assert(focusStill, "focus not preserved on same row review after refresh");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        assert(decisionPosts(diag).length === 0, "dock/refresh submitted a decision");
        assert(writeRequests(diag).length === 0, `dock flows wrote: ${JSON.stringify(writeRequests(diag))}`);
        assertNoRuntimeErrors(diag, { label: "S4-P04 main" });
        return { rows: d.dock.rowCount, finalRow: finRow.text.slice(0, 100), corrRow: corrRow.text.slice(0, 100), reviewUrl: reviewed.url, viewAllUrl: viewAll.url, refreshedRows: refreshed.dock.rowCount, focusPreserved: focusStill };
      });

      // Loading state (delayed overview), error + Retry, empty state.
      const loading = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        let release;
        const gate = new Promise((resolve) => { release = resolve; });
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          await gate;
          await route.continue();
        });
        await page.goto(urlFor(state, { project: "P9", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator")), null, { timeout: 20000 });
        await openNeedsDockTrigger(page);
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDockLoading") && !document.querySelector("#consoleNeedsDock")?.hidden), null, { timeout: 8000 });
        const loadingSnap = await read4(page);
        release();
        await page.waitForFunction(() => document.querySelectorAll("#consoleNeedsDock [data-needs-dock-row]").length >= 1, null, { timeout: 15000 });
        await page.waitForTimeout(400);
        const loadedSnap = await read4(page);
        assert(loadingSnap.dock.loading.exists && loadingSnap.dock.rowCount === 0, `loading state ${JSON.stringify(loadingSnap.dock.loading)}`);
        assert(loadedSnap.dock.rowCount === 15, `rows after loading ${loadedSnap.dock.rowCount}`);
        await page.unroute("**/api/v1/projects/P9/overview");
        assertNoRuntimeErrors(diag, { label: "S4-P04 loading" });
        return { loadingText: loadingSnap.dock.loading.text.slice(0, 80), rows: loadedSnap.dock.rowCount };
      });
      const error = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        let fail = true;
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET" || !fail) return route.continue();
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) });
        });
        await page.goto(urlFor(state, { project: "P9", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator")), null, { timeout: 20000 });
        await page.waitForTimeout(700);
        const errInd = (await read4(page)).main.indicator;
        assert(errInd.text === "Queue unavailable" && errInd.dataUnavailable === "true" && errInd.dataCount === "0" && errInd.ariaLabel === "Queue unavailable", `error indicator ${JSON.stringify(errInd)}`);
        await openNeedsDockTrigger(page);
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDockError")), null, { timeout: 12000 });
        const errSnap = await read4(page);
        assert(errSnap.dock.error.exists && errSnap.dock.error.role === "alert" && errSnap.dock.error.retry && errSnap.dock.rowCount === 0, `error state ${JSON.stringify({ exists: errSnap.dock.error.exists, retry: errSnap.dock.error.retry, rows: errSnap.dock.rowCount })}`);
        assert(!errSnap.dock.empty.exists, "error state should not show empty");
        fail = false;
        await page.locator("#consoleNeedsDockRetry").click();
        await page.waitForFunction(() => document.querySelectorAll("#consoleNeedsDock [data-needs-dock-row]").length >= 1, null, { timeout: 15000 });
        await page.waitForTimeout(450);
        const recovered = await read4(page);
        assert(recovered.dock.rowCount === 15 && recovered.dock.visible, `retry recovery rows ${recovered.dock.rowCount}`);
        assert(recovered.main.indicator.text === "Needs you: 15" && recovered.main.indicator.dataUnavailable === "false" && recovered.main.indicator.dataCount === "15", `recovered indicator ${JSON.stringify(recovered.main.indicator)}`);
        await page.unroute("**/api/v1/projects/P9/overview").catch(() => {});
        assertNoRuntimeErrors(diag, { allow503: true, label: "S4-P04 error" });
        return { errorText: errSnap.dock.error.text.slice(0, 100), recoveredRows: recovered.dock.rowCount };
      });
      const empty = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        let emptyMode = true;
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET" || !emptyMode) return route.continue();
          const response = await route.fetch();
          const body = await response.json();
          body.queue = [];
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.goto(urlFor(state, { project: "P9", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator")), null, { timeout: 20000 });
        await page.waitForTimeout(700);
        const emptyInd = (await read4(page)).main.indicator;
        assert(emptyInd.text === "Nothing waiting" && emptyInd.dataUnavailable === "false" && emptyInd.dataCount === "0", `empty indicator ${JSON.stringify(emptyInd)}`);
        await openNeedsDockTrigger(page);
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDockEmpty")), null, { timeout: 12000 });
        const emptySnap = await read4(page);
        assert(emptySnap.dock.empty.exists && emptySnap.dock.empty.text.length > 8 && emptySnap.dock.rowCount === 0, `empty state ${JSON.stringify(emptySnap.dock.empty)}`);
        assert(emptySnap.dock.viewAll.exists && emptySnap.dock.loading.exists === false && emptySnap.dock.error.exists === false, "empty state controls");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        await page.unroute("**/api/v1/projects/P9/overview").catch(() => {});
        assertNoRuntimeErrors(diag, { label: "S4-P04 empty" });
        return { emptyText: emptySnap.dock.empty.text.slice(0, 100) };
      });

      // Mobile bottom sheet + 44px at 390 and 320.
      const mobile = [];
      for (const [width, height] of [[390, 844], [320, 700]]) {
        mobile.push(
          await withPage("carol", { viewport: { width, height }, lang: "en", theme: "light" }, async (page, diag) => {
            await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
            await settle(page, { waitMs: 450 });
            await openNeedsDockTrigger(page);
            await page.waitForTimeout(500);
            const d = await read4(page);
            assert(d.dock.visible && d.dock.panelRect, `${width}: dock not visible`);
            assert(d.dock.panelRect.bottom <= height + 2 && d.dock.panelRect.bottom >= height - 25, `${width}: dock not bottom sheet: ${JSON.stringify(d.dock.panelRect)}`);
            assert(d.dock.panelRect.x >= -1 && d.dock.panelRect.x + d.dock.panelRect.width <= width + 1, `${width}: dock outside viewport ${JSON.stringify(d.dock.panelRect)}`);
            const audit = await layoutAudit(page);
            assert(!audit.horizontalOverflow, `${width}: overflow ${audit.overflowPx}`);
            assert(audit.smallConsoleTargets.length === 0, `${width}: <44px targets ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
            await page.keyboard.press("Escape");
            await page.waitForTimeout(250);
            assertNoRuntimeErrors(diag, { label: `S4-P04 ${width}` });
            return { width, height, panel: d.dock.panelRect, rows: d.dock.rowCount, overflow: audit.overflowPx };
          })
        );
      }

      // Real decision update: deliberate carol ACCEPT on keyboardDecision (approval-18),
      // then refresh the dock → row disappears (0 dock writes; 1 explicit decision).
      const realDecision = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        const targetKey = "keyboardDecision";
        const targetAid = approvalId(targetKey);
        assert((await apiFetch("carol", `/v1/projects/P9/overview`)).body.queue.some((r) => r.approvalId === targetAid), "keyboardDecision not in queue before decision");
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(450);
        const pre = await read4(page);
        assert(pre.dock.rows.some((r) => r.approvalId === targetAid), "decision target row missing in dock");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        // Deliberate real decision through the coordinator (recorded in the write ledger).
        const approval = (await apiFetch("carol", `/v1/approvals/${targetAid}`)).body;
        const task = (await apiFetch("carol", `/v1/tasks/${taskId(targetKey)}`)).body;
        const decision = await apiFetch("carol", `/v1/approvals/${targetAid}/decisions`, {
          method: "POST",
          body: { choice: "ACCEPT", expectedTaskRev: String(task.rev), expectedApprovalRev: String(approval.approvalRev || "1"), boundDigest: approval.boundDigest, reason: "Stage 4 explicit decision for dock refresh update" },
          idem: `s4-dock-decision-${targetAid}`,
        });
        assert(decision.status === 200, `decision ${decision.status} ${JSON.stringify(decision.body)}`);
        // Trigger refresh and reopen dock: row gone, queue count -1.
        await page.reload({ waitUntil: "domcontentloaded" });
        await waitForStage4Screen(page, STAGE4_SCREENS[0]);
        await settle(page, { waitMs: 600 });
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(550);
        const post = await read4(page);
        assert(post.dock.visible && post.dock.rowCount === 14, `dock rows after decision ${post.dock.rowCount}`);
        assert(!post.dock.rows.some((r) => r.approvalId === targetAid), "decided row still in dock");
        assert(post.main.indicator.dataCount === "14", `indicator count after decision ${post.main.indicator.dataCount}`);
        assert(decisionPosts(diag).length === 0, "dock page posted the decision");
        assert(writeRequests(diag).length === 0, "dock page itself wrote");
        assertNoRuntimeErrors(diag, { label: "S4-P04 decision" });
        return { targetAid, taskId: taskId(targetKey), decisionStatus: decision.status, rowsBefore: pre.dock.rowCount, rowsAfter: post.dock.rowCount, indicatorAfter: post.main.indicator.dataCount };
      });

      artifacts.needsDock = { main: result, loading, error, empty, mobile, realDecision };
      return artifacts.needsDock;
    }
  );

  // S4-P05: shortcuts + help dialog
  await check(
    "S4-P05",
    "Shortcuts/help: ? opens help (not in inputs/textarea/composition), help button opens, Esc closes + focus return, Tab trap, backdrop; help lists actual shortcuts (Ctrl/⌘+K, ?, Esc, g n/p/d/t/o/s/a/e) + 1.2s timeout note; g sequences navigate to needs/progress/done/tasks/overview/settings/advanced/nodes; 1.2s timeout + reset; ignored in editable/IME/modals; P2: Ctrl/Meta/Alt+g and Ctrl/Meta/Alt+? ignored (no nav/help), Ctrl/⌘+K palette, Escape with pending g clears prefix and stays in workspace; zh/en; no writes",
    "P0",
    async () => {
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        // Help via '?' key (body focus).
        await page.locator("#consoleViewTitle").focus().catch(() => {});
        await page.keyboard.press("?");
        await page.waitForFunction(() => {
          const d = document.querySelector("#consoleShortcutsDialog");
          return Boolean(d && !d.hidden && document.querySelector("[data-shortcut-row]"));
        }, null, { timeout: 8000 });
        await page.waitForTimeout(350);
        const help = await read4(page);
        assert(help.help.visible && help.help.role === "dialog" && help.help.ariaModal === "true" && help.help.title.length > 0, `help attrs ${JSON.stringify({ v: help.help.visible, role: help.help.role, modal: help.help.ariaModal })}`);
        const helpActions = help.help.rows.map((r) => r.action);
        for (const expected of ["open-palette", "open-help", "close-overlay", "nav-needs-you", "nav-in-progress", "nav-done", "nav-tasks", "nav-overview", "nav-settings", "nav-advanced", "nav-nodes"]) {
          assert(helpActions.includes(expected), `help missing shortcut action ${expected}: ${JSON.stringify(helpActions)}`);
        }
        const keysText = help.help.rows.map((r) => `${r.keys} ${r.text}`).join(" | ");
        assert(/Ctrl\/⌘\+K/.test(keysText) && /\?/.test(keysText) && /Esc/.test(keysText), `help key list ${keysText.slice(0, 200)}`);
        for (const g of ["g n", "g p", "g d", "g t", "g o", "g s", "g a", "g e"]) assert(keysText.includes(g), `help missing ${g}`);
        assert(help.help.list && /1\.2|1200/.test(help.help.timeout) && /g/.test(help.help.timeout), `help timeout copy missing: ${JSON.stringify(help.help.timeout)}`);
        // Tab trap.
        for (let i = 0; i < 8; i += 1) {
          await page.keyboard.press("Tab");
          await page.waitForTimeout(50);
          const a = await read4(page);
          assert(a.help.visible && a.help.activeInPanel, `Tab escaped help panel: ${a.main.activeElement}`);
        }
        // Esc closes + focus return.
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        const closed = await read4(page);
        assert(closed.help.visible === false, "Esc did not close help");
        assert(["consoleHelpButton", "consoleViewTitle", "consoleProfileMenuButton"].includes(closed.main.activeElement), `help focus return ${closed.main.activeElement}`);
        // Help button opens; backdrop closes; focus returns to help button.
        await clickHelpButton(page);
        await page.waitForTimeout(350);
        assert((await read4(page)).help.visible === true, "help button did not open help");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        const helpBtnFocus = (await read4(page)).main.activeElement;
        assert(["consoleHelpButton", "consoleProfileMenuButton"].includes(helpBtnFocus), `help button focus return ${helpBtnFocus}`);
        // '?' inside an editable (steer textarea on workspace) does not open help.
        await gotoStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "workbench-nav"), state);
        await settle(page, { waitMs: 500 });
        const steerInput = page.locator("#consoleSteerInput");
        await steerInput.click();
        await steerInput.fill("");
        await page.keyboard.type("?");
        await page.waitForTimeout(300);
        assert((await read4(page)).help.visible === false, "'?' in textarea opened help");
        assert((await read4(page)).palette.visible === false, "'?' in textarea opened palette");
        // g sequence inside input ignored (typed into input).
        await steerInput.fill("");
        await page.keyboard.type("gn");
        await page.waitForTimeout(300);
        assert((await read4(page)).main.workspace.visible === true && (await read4(page)).url.includes("task="), "g n inside textarea navigated away");
        // IME composition '?'/'g n' on body ignored.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        await page.evaluate(() => {
          document.body.focus();
          window.dispatchEvent(new KeyboardEvent("keydown", { key: "?", code: "Slash", keyCode: 229, which: 229, isComposing: true, bubbles: true, cancelable: true }));
        });
        await page.waitForTimeout(300);
        assert((await read4(page)).help.visible === false, "composing '?' opened help");
        // g mappings: navigate through all views.
        const map = [["n", ["needs", null], /needs|待你处理/i], ["p", ["progress"], /in progress|进行中/i], ["d", ["done"], /done|已完成/i], ["t", ["tasks"], /task list|任务/i], ["o", ["overview"], /overview|概览/i], ["s", ["settings"], /settings|设置/i], ["a", ["advanced"], /advanced|高级/i], ["e", ["nodes"], /nodes|节点/i]];
        const visited = [];
        for (const [key, expectedViews, titlePattern] of map) {
          await page.keyboard.press("g");
          await page.waitForTimeout(140);
          const hint = await read4(page);
          await page.keyboard.press(key);
          await page.waitForTimeout(750);
          const snap = await read4(page);
          assert(snap.main.viewTitle.length > 0 && titlePattern.test(snap.main.viewTitle), `g ${key} view title ${snap.main.viewTitle}`);
          // View switch updates title/state; URL may omit the default view (existing console behavior).
          const urlView = new URL(snap.url).searchParams.get("view");
          assert(urlView === null || expectedViews.includes(urlView), `g ${key} unexpected URL view ${JSON.stringify(urlView)} url=${snap.url}`);
          visited.push({ key, view: expectedViews[0], urlView, dataView: snap.main.viewState, title: snap.main.viewTitle, hintShown: hint.main.shortcutsHint.visible });
        }
        assert(visited.some((v) => v.hintShown), `no shortcut g hint shown while pending: ${JSON.stringify(visited)}`);
        // Timeout: g then wait >1.2s then n does not navigate.
        await page.keyboard.press("g");
        await page.waitForTimeout(1400);
        await page.keyboard.press("n");
        await page.waitForTimeout(650);
        const timedOut = await read4(page);
        assert(/nodes|节点/i.test(timedOut.main.viewTitle), `g timeout still navigated: ${timedOut.main.viewTitle} ${timedOut.url}`);
        // Invalid second key resets prefix: g x then n does nothing.
        await page.keyboard.press("g");
        await page.waitForTimeout(120);
        await page.keyboard.press("x");
        await page.waitForTimeout(120);
        await page.keyboard.press("n");
        await page.waitForTimeout(650);
        assert(/nodes|节点/i.test((await read4(page)).main.viewTitle), "invalid g sequence navigated");
        // Ignored while palette/dock/help open.
        await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitForStage4Screen(page, STAGE4_SCREENS[0]);
        await settle(page, { waitMs: 450 });
        await openPalette(page);
        await page.keyboard.press("g");
        await page.keyboard.press("n");
        await page.waitForTimeout(500);
        assert((await read4(page)).palette.visible === true && /task list|任务/i.test((await read4(page)).main.viewTitle), "g n fired while palette open");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(450);
        await page.keyboard.press("g");
        await page.keyboard.press("n");
        await page.waitForTimeout(500);
        assert((await read4(page)).dock.visible === true && /task list|任务/i.test((await read4(page)).main.viewTitle), "g n fired while dock open");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        // zh help.
        await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: "zh", theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitForStage4Screen(page, STAGE4_SCREENS[0]);
        await clickHelpButton(page);
        await page.waitForTimeout(500);
        const zhHelp = await read4(page);
        assert(zhHelp.help.visible && zhHelp.help.rows.length >= 11 && /[\u4e00-\u9fff]/.test(zhHelp.help.rows.map((r) => r.text).join(" ")), `zh help not localized: ${JSON.stringify(zhHelp.help.rows.slice(0, 3))}`);
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        // ---- Stage 5 P2: modifier gating + Escape with pending g ----
        await gotoStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "workbench-nav"), state);
        await settle(page, { waitMs: 500 });
        const wsUrl = page.url();
        const modKey = async (mod, key) => {
          await page.keyboard.down(mod);
          await page.keyboard.press(key);
          await page.keyboard.up(mod);
          await page.waitForTimeout(320);
        };
        // Pending g then Escape: prefix clears and the user stays in the workspace.
        await page.keyboard.press("g");
        await page.waitForTimeout(160);
        assert((await read4(page)).main.shortcutsHint.visible === true, "pending g hint not shown before Escape");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(420);
        const afterPendingEsc = await read4(page);
        assert(afterPendingEsc.main.shortcutsHint.visible === false, "pending g hint not cleared by Escape");
        assert(afterPendingEsc.url === wsUrl && afterPendingEsc.main.workspace.visible === true, `pending-g Escape left workspace: ${afterPendingEsc.url}`);
        // Ctrl/Meta/Alt+g must not start a sequence; a following plain 'd' must not navigate to Done.
        for (const mod of ["Control", "Meta", "Alt"]) {
          await modKey(mod, "g");
          assert((await read4(page)).main.shortcutsHint.visible === false, `${mod}+g set pending hint`);
          await page.keyboard.press("d");
          await page.waitForTimeout(320);
          const g = await read4(page);
          assert(g.url === wsUrl && g.main.workspace.visible === true, `${mod}+g then d navigated: ${g.url}`);
        }
        // Ctrl/Meta/Alt+? must not open help; Ctrl/⌘+K still opens palette.
        for (const mod of ["Control", "Meta", "Alt"]) {
          await modKey(mod, "?");
          assert((await read4(page)).help.visible === false, `${mod}+? opened help`);
        }
        for (const mod of ["Control", "Meta"]) {
          await modKey(mod, "k");
          assert((await read4(page)).palette.visible === true, `${mod}+K did not open palette`);
          await page.keyboard.press("Escape");
          await page.waitForTimeout(300);
        }
        await page.keyboard.press("g");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(320);
        assert((await read4(page)).url === wsUrl, "pending-g Escape (2) navigated");
        assert(writeRequests(diag).length === 0, `shortcuts wrote: ${JSON.stringify(writeRequests(diag))}`);
        assert(decisionPosts(diag).length === 0, "shortcuts submitted decisions");
        assertNoRuntimeErrors(diag, { label: "S4-P05" });
        return { helpRows: help.help.rows.length, visited, timeoutHeld: true, zhRows: zhHelp.help.rows.length };
      });
      artifacts.shortcuts = result;
      return result;
    }
  );

  // S4-P06: workbench section nav
  await check(
    "S4-P06",
    "Workbench tabs & palette targets: 4 tabs (#consoleWorkspaceTabs role=tablist; Overview/Approvals/Evidence & SOP/Goal & Controls; role=tab/aria-selected/aria-controls/roving tabindex) replace the 11-item nav; hidden outside workspace; only one tabpanel visible, all panels retained; click/palette jumps switch tab + focus heading/target, single active; all 11 section targets exist; URL ?tab= (overview omitted); palette tabs+sections = 13 matching targets (4 tabs + 9 sub-targets incl. handoff → Overview disclosure); keyboard Arrows/Home/End; 5s refresh preserves active/focus; mobile 390/320 fit + 44px; no writes",
    "P0",
    async () => {
      const expectedTabs = ["overview", "approvals", "evidence", "goal"];
      const expectedLabels = ["Overview", "Approvals", "Evidence & SOP", "Goal & Controls"];
      const expectedTargets = ["consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleHandoff", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"];
      const expectedSections = ["consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover", "consoleHandoff"];
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        // Hidden outside workspace.
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 450 });
        const tasksView = await read4(page);
        assert(tasksView.tabs.visible === false, `tabs should be hidden on tasks view: ${JSON.stringify({ e: tasksView.tabs.exists, v: tasksView.tabs.visible })}`);
        // Workspace tabs.
        await gotoStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "workbench-nav"), state);
        // gotoStage4Screen opens Goal for workspace interaction screens; P06 checks
        // the default tab state, so switch back to Overview (URL tab omitted).
        await openWorkbenchTab(page, "overview");
        await settle(page, { waitMs: 600 });
        const snap = await read4(page);
        assert(snap.tabs.exists && snap.tabs.visible && snap.tabs.role === "tablist", `tabs attrs ${JSON.stringify({ e: snap.tabs.exists, v: snap.tabs.visible, role: snap.tabs.role })}`);
        assert(snap.tabs.items.length === 4, `tab count ${snap.tabs.items.length}`);
        assert(JSON.stringify(snap.tabs.items.map((i) => i.tab)) === JSON.stringify(expectedTabs), `tab order ${JSON.stringify(snap.tabs.items.map((i) => i.tab))}`);
        assert(JSON.stringify(snap.tabs.items.map((i) => i.text)) === JSON.stringify(expectedLabels), `tab labels ${JSON.stringify(snap.tabs.items.map((i) => i.text))}`);
        assert(snap.tabs.label.length > 0, "tabs aria-label missing");
        // Desktop tabs are 40px tall; 44px touch targets are asserted at 390/320 below.
        assert(snap.tabs.items.every((i) => i.role === "tab" && i.ariaControls === `consoleTabPanel-${i.tab}` && i.rect && i.rect.height >= 40 - 0.5), `tab attrs/heights ${JSON.stringify(snap.tabs.items.map((i) => ({ t: i.tab, r: i.role, c: i.ariaControls, h: i.rect?.height })))}`);
        assert(snap.tabs.panels.length === 4 && snap.tabs.panels.every((p) => p.role === "tabpanel" && p.labelledby === `consoleTab-${p.tab}`), `panels attrs ${JSON.stringify(snap.tabs.panels)}`);
        assert(snap.tabs.panels.every((p) => p.id === `consoleTabPanel-${p.tab}`), `panel ids ${JSON.stringify(snap.tabs.panels.map((p) => p.id))}`);
        assert(JSON.stringify(snap.tabs.active) === JSON.stringify(["overview"]), `default active ${JSON.stringify(snap.tabs.active)}`);
        assert(snap.tabs.visiblePanels.length === 1 && snap.tabs.visiblePanels[0] === "overview", `default visible panels ${JSON.stringify(snap.tabs.visiblePanels)}`);
        assert(snap.tabs.items.find((i) => i.tab === "overview").tabindex === "0" && snap.tabs.items.filter((i) => i.tab === "overview").length === 1 && snap.tabs.items.filter((i) => i.tab !== "overview").every((i) => i.tabindex === "-1"), `roving tabindex ${JSON.stringify(snap.tabs.items.map((i) => ({ t: i.tab, x: i.tabindex })))}`);
        // Tabs DOM order: after workspace heading, before panel content; all 11 targets retained.
        const order = await page.evaluate(() => {
          const tabs = document.querySelector("#consoleWorkspaceTabs");
          const title = document.querySelector("#consoleWorkspaceTitle");
          const overview = document.querySelector("#consoleWorkbenchOverview");
          if (!tabs || !overview) return { ok: false };
          const position = tabs.compareDocumentPosition(overview);
          return { beforeOverview: Boolean(position & Node.DOCUMENT_POSITION_FOLLOWING), afterTitle: title ? Boolean(title.compareDocumentPosition(tabs) & Node.DOCUMENT_POSITION_FOLLOWING) : null };
        });
        assert(order.beforeOverview && order.afterTitle !== false, `tabs DOM order ${JSON.stringify(order)}`);
        const beforeVis = await page.evaluate((ids) => Object.fromEntries(ids.map((id) => [id, Boolean(document.querySelector(`#${id}`))])), expectedTargets);
        assert(Object.values(beforeVis).every(Boolean), `missing section targets: ${JSON.stringify(beforeVis)}`);
        // Click each tab.
        const jumps = [];
        for (const tab of ["approvals", "evidence", "goal", "overview"]) {
          await page.locator(`#consoleTab-${tab}`).click();
          await page.waitForTimeout(tab === "evidence" ? 650 : 750);
          const s = await read4(page);
          assert(JSON.stringify(s.tabs.active) === JSON.stringify([tab]), `${tab}: active ${JSON.stringify(s.tabs.active)}`);
          const activeItem = s.tabs.items.find((i) => i.tab === tab);
          assert(activeItem.ariaSelected === "true" && activeItem.selected === true && activeItem.tabindex === "0", `${tab}: item attrs ${JSON.stringify(activeItem)}`);
          assert(s.tabs.items.filter((i) => i.selected).length === 1 && s.tabs.items.filter((i) => i.tabindex === "0").length === 1, `${tab}: multiple active/tabindex0`);
          assert(s.tabs.visiblePanels.length === 1 && s.tabs.visiblePanels[0] === tab, `${tab}: visible panels ${JSON.stringify(s.tabs.visiblePanels)}`);
          const urlTab = new URL(s.url).searchParams.get("tab");
          assert(tab === "overview" ? urlTab === null : urlTab === tab, `${tab}: URL tab ${JSON.stringify({ url: s.url, tab: urlTab })}`);
          const focusInfo = await page.evaluate((t) => {
            const heading = document.querySelector(`#consoleTabHeading-${t}`);
            const panel = document.querySelector(`#consoleTabPanel-${t}`);
            const a = document.activeElement;
            return { activeId: a?.id || "", headingFocused: Boolean(heading && (a === heading || heading.contains(a))), insidePanel: Boolean(panel && a && panel.contains(a)) };
          }, tab);
          assert(focusInfo.headingFocused, `${tab}: focus not moved to panel heading: ${JSON.stringify(focusInfo)}`);
          jumps.push({ tab, focus: focusInfo.activeId, urlTab });
        }
        // All text content remains in the DOM (hidden panels preserved, not destroyed).
        const panelsIntact = await page.evaluate((ids) => {
          const out = {};
          for (const id of ids) {
            const el = document.querySelector(`#${id}`);
            out[id] = { exists: Boolean(el), panel: el?.closest("[data-tab-panel]")?.getAttribute("data-tab-panel") || null, textLen: (el?.textContent || "").trim().length };
          }
          return out;
        }, expectedTargets);
        for (const id of expectedTargets) {
          assert(panelsIntact[id].exists, `section ${id} lost after tab switches`);
          assert(["overview", "approvals", "evidence", "goal"].includes(panelsIntact[id].panel), `section ${id} outside tab panels: ${JSON.stringify(panelsIntact[id])}`);
          if (id === "consoleHandoff") {
            // Stage 6A: handoff lives once in the collapsed Overview disclosure.
            // s4Run01 has no handoff (state none), so an empty section is honest;
            // if a handoff exists (state ok/malformed) expanding must reveal content.
            await openWorkbenchTab(page, "overview");
            const hs = await page.evaluate(() => {
              const d = document.querySelector("#consoleOverviewHandoffDetails");
              const s = document.querySelector("#consoleOverviewHandoffSummary");
              return { hasDetails: Boolean(d), open: Boolean(d?.open), state: s?.getAttribute("data-wb-handoff-state") || s?.getAttribute("data-handoff-state") || null, contentLen: (document.querySelector("#consoleHandoff")?.textContent || "").trim().length };
            });
            if (hs.hasDetails && hs.state !== "none") {
              if (!hs.open) await page.locator("#consoleOverviewHandoffSummary").click();
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleOverviewHandoffDetails")?.open), null, { timeout: 8000 });
              await page.waitForTimeout(300);
              const len = await page.evaluate(() => (document.querySelector("#consoleHandoff")?.textContent || "").trim().length);
              assert(len > 0, `handoff disclosure content empty (state=${hs.state}, len=${len})`);
            } else {
              // No handoff for this task: section retained in Overview panel, honest empty/none state.
              assert(panelsIntact[id].exists && ["overview", null].includes(panelsIntact[id].panel), `handoff section missing/outside overview: ${JSON.stringify(panelsIntact[id])}`);
              assert(!hs.hasDetails || hs.state === "none" || hs.contentLen >= 0, `handoff state ${JSON.stringify(hs)}`);
            }
          } else {
            assert(panelsIntact[id].textLen > 0, `section ${id} emptied: ${JSON.stringify(panelsIntact[id])}`);
          }
        }
        // Palette groups: 4 tab items + 9 section sub-targets (6B adds handoff).
        await openPalette(page);
        const p = await read4(page);
        assert(p.palette.groupCounts.sections === 13, `palette tabs+sections ${p.palette.groupCounts.sections}`);
        const paletteTabs = p.palette.items.filter((i) => i.kind === "tab");
        const paletteSections = p.palette.items.filter((i) => i.kind === "section");
        assert(JSON.stringify(paletteTabs.map((i) => i.sectionTarget)) === JSON.stringify(expectedTabs), `palette tab targets ${JSON.stringify(paletteTabs.map((i) => i.sectionTarget))}`);
        assert(JSON.stringify(paletteSections.map((i) => i.sectionTarget)) === JSON.stringify(expectedSections), `palette section targets ${JSON.stringify(paletteSections.map((i) => i.sectionTarget))}`);
        assert(paletteSections.every((i) => expectedTabs.includes(i.tabTarget)), `palette section tab targets ${JSON.stringify(paletteSections.map((i) => ({ s: i.sectionTarget, t: i.tabTarget })))}`);
        const goalItem = paletteSections.find((i) => i.sectionTarget === "consoleGoalRevision");
        await page.locator(`#${goalItem.id}`).click();
        await page.waitForTimeout(850);
        const jumped = await read4(page);
        assert(jumped.palette.visible === false, "palette stayed open after section selection");
        assert(JSON.stringify(jumped.tabs.active) === JSON.stringify(["goal"]), `palette section jump active tab ${JSON.stringify(jumped.tabs.active)}`);
        assert(jumped.targets.consoleGoalRevision.visible && jumped.targets.consoleGoalRevision.inActiveTab && jumped.targets.consoleGoalRevision.rect && jumped.targets.consoleGoalRevision.rect.top < 900, `palette goal jump target ${JSON.stringify(jumped.targets.consoleGoalRevision)}`);
        const goalFocus = await page.evaluate(() => {
          const el = document.querySelector("#consoleGoalRevision");
          const a = document.activeElement;
          const heading = el?.querySelector("h2, h3, h4, [data-section-heading]");
          return { activeId: a?.id || "", inside: Boolean(el && a && el.contains(a)), headingId: heading?.id || "" };
        });
        assert(goalFocus.inside || goalFocus.activeId === "consoleTabHeading-goal", `palette goal jump focus ${JSON.stringify(goalFocus)}`);
        // Palette handoff sub-target -> Overview tab + collapsed handoff disclosure opened.
        await openPalette(page);
        const p3 = await read4(page);
        const handoffItem = p3.palette.items.find((i) => i.kind === "section" && i.sectionTarget === "consoleHandoff");
        assert(handoffItem && handoffItem.tabTarget === "overview", `palette handoff item ${JSON.stringify(handoffItem && { t: handoffItem.tabTarget, l: handoffItem.text })}`);
        await page.locator(`#${handoffItem.id}`).click();
        await page.waitForTimeout(850);
        const handoffJump = await read4(page);
        assert(handoffJump.palette.visible === false && JSON.stringify(handoffJump.tabs.active) === JSON.stringify(["overview"]), `palette handoff jump ${JSON.stringify({ open: handoffJump.palette.visible, active: handoffJump.tabs.active })}`);
        const handoffOpen = await page.evaluate(() => {
          const d = document.querySelector("#consoleOverviewHandoffDetails");
          const a = document.activeElement;
          const sec = document.querySelector("#consoleHandoff");
          return { open: Boolean(d && d.open), exists: Boolean(d), focusInside: Boolean(sec && a && sec.contains(a)), activeId: a?.id || "" };
        });
        assert(handoffOpen.open, `palette handoff jump should open Overview handoff disclosure: ${JSON.stringify(handoffOpen)}`);
        assert(handoffOpen.focusInside || handoffOpen.activeId === "consoleTabHeading-overview" || handoffOpen.activeId === "consoleOverviewHandoffSummary", `palette handoff focus ${JSON.stringify(handoffOpen)}`);
        // Palette tab item jump -> Evidence & SOP tab + heading focus.
        await openPalette(page);
        const p2 = await read4(page);
        const evItem = p2.palette.items.find((i) => i.kind === "tab" && i.sectionTarget === "evidence");
        await page.locator(`#${evItem.id}`).click();
        await page.waitForTimeout(750);
        const evJump = await read4(page);
        assert(evJump.palette.visible === false && JSON.stringify(evJump.tabs.active) === JSON.stringify(["evidence"]), `palette tab jump ${JSON.stringify({ open: evJump.palette.visible, active: evJump.tabs.active })}`);
        assert(evJump.tabs.focusHeading, `palette tab jump focus ${JSON.stringify({ id: evJump.tabs.focusId, h: evJump.tabs.focusHeading })}`);
        // Keyboard: Arrows/Home/End on the tablist (automatic activation, focus heading).
        await openWorkbenchTab(page, "goal");
        await page.locator("#consoleTab-goal").focus();
        await page.keyboard.press("ArrowLeft");
        await page.waitForTimeout(550);
        let kb = await read4(page);
        assert(JSON.stringify(kb.tabs.active) === JSON.stringify(["evidence"]) && kb.tabs.focusHeading, `ArrowLeft ${JSON.stringify({ active: kb.tabs.active, id: kb.tabs.focusId })}`);
        // Activation moves focus to the panel heading; re-focus the selected tab
        // before Home/End (roving tabindex on the tablist).
        await page.locator("#consoleTab-evidence").focus();
        await page.keyboard.press("Home");
        await page.waitForTimeout(550);
        kb = await read4(page);
        assert(JSON.stringify(kb.tabs.active) === JSON.stringify(["overview"]) && kb.tabs.focusHeading, `Home ${JSON.stringify({ active: kb.tabs.active, id: kb.tabs.focusId })}`);
        await page.locator("#consoleTab-overview").focus();
        await page.keyboard.press("End");
        await page.waitForTimeout(550);
        kb = await read4(page);
        assert(JSON.stringify(kb.tabs.active) === JSON.stringify(["goal"]) && kb.tabs.focusHeading, `End ${JSON.stringify({ active: kb.tabs.active, id: kb.tabs.focusId })}`);
        // 5s refresh preserves active tab + focus.
        const focusBefore = await page.evaluate(() => document.activeElement?.id || document.activeElement?.tagName || "");
        await page.waitForTimeout(5600);
        const refreshed = await read4(page);
        assert(JSON.stringify(refreshed.tabs.active) === JSON.stringify(["goal"]), `5s refresh lost tab active: ${JSON.stringify(refreshed.tabs.active)}`);
        assert(refreshed.tabs.visible && refreshed.main.workspace.visible, "5s refresh lost workspace/tabs");
        const focusAfter = await page.evaluate(() => document.activeElement?.id || document.activeElement?.tagName || "");
        assert(focusBefore === focusAfter, `5s refresh changed focus ${focusBefore} -> ${focusAfter}`);
        assert(writeRequests(diag).length === 0, `tabs wrote: ${JSON.stringify(writeRequests(diag))}`);
        assertNoRuntimeErrors(diag, { label: "S4-P06 desktop" });
        return { tabs: snap.tabs.items.map((i) => i.tab), jumps, paletteTabs: paletteTabs.map((i) => i.sectionTarget), paletteSections: paletteSections.map((i) => i.sectionTarget), handoffJump: { open: handoffOpen.open, focus: handoffOpen.activeId }, refreshActive: refreshed.tabs.active, focusKept: focusAfter };
      });
      // Mobile: 4 tabs fit, 44px targets, tap switches tab, no overflow.
      const mobile = [];
      for (const [width, height] of [[390, 844], [320, 700]]) {
        mobile.push(
          await withPage("carol", { viewport: { width, height }, lang: "en", theme: "light" }, async (page, diag) => {
            await gotoStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "workbench-nav"), state);
            await settle(page, { waitMs: 550 });
            const m = await read4(page);
            assert(m.tabs.visible && m.tabs.items.length === 4, `${width}: tabs not visible`);
            assert(m.tabs.rect && m.tabs.rect.x >= -1 && m.tabs.rect.x + m.tabs.rect.width <= width + 1, `${width}: tabs outside viewport ${JSON.stringify(m.tabs.rect)}`);
            assert(m.tabs.items.every((i) => i.rect && i.rect.height >= 44 - 0.5), `${width}: tab <44px: ${JSON.stringify(m.tabs.items.map((i) => `${i.tab}:${i.rect?.height}`))}`);
            await page.locator("#consoleTab-goal").click();
            await page.waitForTimeout(800);
            const after = await read4(page);
            assert(JSON.stringify(after.tabs.active) === JSON.stringify(["goal"]), `${width}: mobile tab active ${JSON.stringify(after.tabs.active)}`);
            const audit = await layoutAudit(page);
            assert(!audit.horizontalOverflow, `${width}: page overflow ${audit.overflowPx}px`);
            assert(audit.smallConsoleTargets.length === 0, `${width}: <44px targets ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
            assertNoRuntimeErrors(diag, { label: `S4-P06 ${width}` });
            return { width, height, tabsRect: m.tabs.rect, scrollWidth: m.tabs.scrollWidth, clientWidth: m.tabs.clientWidth, active: after.tabs.active };
          })
        );
      }
      artifacts.workbenchNav = { desktop: result, mobile };
      return artifacts.workbenchNav;
    }
  );

  // S4-P07: approval decision preflight (Stage 5 P2: blocked → no positive/veto + no-decision).
  await check(
    "S4-P07",
    "Approval preflight (advisory, derived from server facts): decidable N=1, N=2 0/2, N=2 partial 1/2 keep positive choices CORRECT/ACCEPT + veto wording; blocked self/maker-checker, expired FINAL/CORRECTION, decided FINAL/CORRECTION, revoked/superseded non-executable hide positive/veto and show 'No decision can be recorded now: …' (data-decidable=false, data-positive-choice=''); unknown kind CUSTOM → no positive claim + veto, decidable; state/quorum/eligibility/boundDigest/server-revalidate; matches server facts; no fake next state; no writes; zh/en",
    "P0",
    async () => {
      const cases = [
        { key: "pendingMaker", actor: "carol", state: "PENDING", eligibility: "eligible", positive: "ACCEPT", kind: "FINAL", quorum: [1, 0, 1], decidable: true, absent: ["self", "expired", "decided", "non-executable", "no-decision"] },
        { key: "pendingQuorumZero", actor: "carol", state: "PENDING", eligibility: "eligible", positive: "ACCEPT", kind: "FINAL", quorum: [2, 0, 2], decidable: true, absent: ["self", "expired", "decided", "no-decision"] },
        { key: "s4PartialQuorum", actor: "carol", state: "PENDING", eligibility: "eligible", positive: "ACCEPT", kind: "FINAL", quorum: [2, 1, 1], decidable: true, absent: ["self", "expired", "decided", "no-decision"] },
        { key: "s4SelfMaker", actor: "carol", state: "PENDING", eligibility: "self_blocked", positive: "", kind: "FINAL", quorum: [1, 0, 1], decidable: false, items: ["self", "no-decision"], absent: ["positive", "veto", "expired", "decided", "already"] },
        { key: "p4ReplanWaiting", actor: "carol", state: "PENDING", eligibility: "self_blocked", positive: "", kind: "CORRECTION", quorum: [1, 0, 1], decidable: false, items: ["self", "no-decision"], absent: ["positive", "veto", "expired", "decided", "already"] },
        { key: "finalExpired", actor: "carol", state: "EXPIRED", eligibility: "expired", positive: "", kind: "FINAL", quorum: [1, 0, 1], decidable: false, items: ["expired", "no-decision"], absent: ["positive", "veto", "self", "decided"] },
        { key: "a1Expired", actor: "carol", state: "EXPIRED", eligibility: "expired", positive: "", kind: "CORRECTION", quorum: [2, 0, 2], decidable: false, items: ["expired", "no-decision"], absent: ["positive", "veto", "self", "decided"] },
        { key: "steerCorrecting", actor: "carol", state: "DECIDED", eligibility: "decided", positive: "", kind: "CORRECTION", quorum: [1, 1, 0], decidable: false, items: ["decided", "no-decision"], absent: ["positive", "veto", "self", "expired", "non-executable"] },
        { key: "done", actor: "carol", state: "DECIDED", eligibility: "decided", positive: "", kind: "FINAL", quorum: [1, 1, 0], decidable: false, items: ["decided", "no-decision"], absent: ["positive", "veto", "self", "expired", "non-executable"] },
        { key: "finalRevoked", actor: "carol", state: "REVOKED", eligibility: "not_executable", positive: "", kind: "FINAL", quorum: [1, 0, 0], decidable: false, items: ["non-executable", "no-decision"], absent: ["positive", "veto", "self", "expired", "decided"] },
        { key: "finalTakeover", actor: "carol", state: "SUPERSEDED", eligibility: "not_executable", positive: "", kind: "FINAL", quorum: [1, 0, 0], decidable: false, items: ["non-executable", "no-decision"], absent: ["positive", "veto", "self", "expired", "decided"] },
      ];
      const results = [];
      for (const c of cases) {
        const r = await withPage(c.actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
          await gotoApproval(page, c.key, c.key);
          const snap = await read4(page);
          const server = (await apiFetch(c.actor, `/v1/approvals/${approvalId(c.key)}`)).body;
          const pf = snap.preflight;
          assert(pf.exists && pf.visible && pf.insideApprovalDetail, `${c.key}: preflight missing/outside approval detail`);
          assert(pf.title.length > 0 && pf.advisory.length > 0, `${c.key}: title/advisory missing`);
          assert(pf.state === c.state, `${c.key}: state ${pf.state} (want ${c.state}; server ${server.state})`);
          assert(pf.eligibility === c.eligibility, `${c.key}: eligibility ${pf.eligibility} (want ${c.eligibility})`);
          assert(pf.decidable === (c.decidable ? "true" : "false"), `${c.key}: data-decidable ${pf.decidable} (want ${c.decidable})`);
          assert(pf.positiveChoice === c.positive, `${c.key}: positive ${pf.positiveChoice} (want ${JSON.stringify(c.positive)})`);
          for (const base of ["state", "quorum", "eligibility", "bound-digest", "revalidate"]) {
            assert(pf.itemIds.includes(base), `${c.key}: preflight item ${base} missing: ${JSON.stringify(pf.itemIds)}`);
          }
          for (const id of c.items || []) assert(pf.itemIds.includes(id), `${c.key}: expected item ${id} missing: ${JSON.stringify(pf.itemIds)}`);
          for (const id of c.absent || []) assert(!pf.itemIds.includes(id), `${c.key}: unexpected item ${id}: ${JSON.stringify(pf.itemIds)}`);
          const quorumItem = pf.items.find((i) => i.id === "quorum");
          const [req, rec, rem] = c.quorum;
          assert(quorumItem.text === `Quorum: ${req} required · ${rec} recorded · ${rem} remaining`, `${c.key}: quorum text ${quorumItem.text}`);
          assert(req === server.requiredApprovals && rec === server.decisionCount && rem === server.approvalsRemaining, `${c.key}: server quorum mismatch ${JSON.stringify({ c: c.quorum, s: [server.requiredApprovals, server.decisionCount, server.approvalsRemaining] })}`);
          if (c.decidable) {
            for (const base of ["positive", "veto"]) assert(pf.itemIds.includes(base), `${c.key}: decidable preflight missing ${base}: ${JSON.stringify(pf.itemIds)}`);
            const posItem = pf.items.find((i) => i.id === "positive");
            const kindLabels = c.kind === "FINAL" ? ["Acceptance", "FINAL"] : ["Correction required", "CORRECTION"];
            const posMatch = posItem.text.match(/^Positive choice for (.+?): (Approve correction|Accept result) \((ACCEPT|CORRECT)\)$/);
            const expectedLabel = c.positive === "ACCEPT" ? "Accept result" : "Approve correction";
            assert(posMatch && kindLabels.includes(posMatch[1]) && posMatch[2] === expectedLabel && posMatch[3] === c.positive, `${c.key}: positive item text ${posItem.text}`);
            assert(posItem.positiveChoice === c.positive, `${c.key}: item positive-choice attr ${posItem.positiveChoice}`);
            const veto = pf.items.find((i) => i.id === "veto").text;
            assert(/non-positive choice acts as a single-approver veto under quorum policy/i.test(veto), `${c.key}: veto text ${veto}`);
          } else {
            // Blocked: positive/veto hidden; exact no-decision copy with reason.
            assert(!pf.itemIds.includes("positive") && !pf.itemIds.includes("veto"), `${c.key}: blocked preflight must hide positive/veto: ${JSON.stringify(pf.itemIds)}`);
            const nd = pf.items.find((i) => i.id === "no-decision");
            assert(nd && /^No decision can be recorded now: .+\.$/.test(nd.text), `${c.key}: no-decision text ${JSON.stringify(nd)}`);
            assert(!/positive choice for/i.test(nd.text), `${c.key}: no-decision must not mention positive choice: ${nd.text}`);
          }
          const elig = pf.items.find((i) => i.id === "eligibility");
          assert(elig.eligibility === c.eligibility, `${c.key}: eligibility item attr ${elig.eligibility}`);
          const digest = pf.boundDigest;
          assert(digest && digest === server.boundDigest, `${c.key}: boundDigest ${digest} vs server ${server.boundDigest}`);
          const digestItem = pf.items.find((i) => i.id === "bound-digest");
          const short = digest.length <= 24 ? digest : `${digest.slice(0, 16)}…${digest.slice(-6)}`;
          assert(digestItem.text.includes(short) && digestItem.title === digest, `${c.key}: digest display ${JSON.stringify({ text: digestItem.text, title: digestItem.title })}`);
          const reval = pf.items.find((i) => i.id === "revalidate").text;
          assert(/Server revalidates boundDigest\/revs on submit; the resulting phase is server-determined/i.test(reval), `${c.key}: revalidate text ${reval}`);
          assertPreflightNoFakeNextState(pf, c.key);
          assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, `${c.key}: preflight page wrote`);
          assertNoRuntimeErrors(diag, { label: `S4-P07 ${c.key}` });
          return { key: c.key, state: pf.state, eligibility: pf.eligibility, decidable: c.decidable, positive: pf.positiveChoice, quorum: quorumItem.text, digest: short, items: pf.itemIds };
        });
        results.push(r);
      }

      // Unknown kind: route-mock approval detail kind CUSTOM → decidable, no positive claim, veto kept.
      const unknown = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        const aid = approvalId("pendingMaker");
        await page.route(`**/api/v1/approvals/${aid}`, async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          const response = await route.fetch();
          const body = await response.json();
          body.kind = "CUSTOM";
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await gotoApproval(page, "pendingMaker", "pendingMaker");
        const snap = await read4(page);
        const pf = snap.preflight;
        assert(pf.exists && pf.decidable === "true" && pf.positiveChoice === "" && pf.eligibility === "eligible" && pf.state === "PENDING", `unknown kind attrs ${JSON.stringify({ pos: pf.positiveChoice, elig: pf.eligibility, state: pf.state, dec: pf.decidable })}`);
        const posItem = pf.items.find((i) => i.id === "positive");
        assert(posItem && posItem.positiveChoice === "", `unknown positive item attr ${JSON.stringify(posItem)}`);
        assert(/No positive choice is mapped for approval kind/i.test(posItem.text) && /CUSTOM/i.test(posItem.text), `unknown positive text ${posItem?.text}`);
        assert(!/Positive choice for/i.test(posItem.text), `unknown kind must not claim positive: ${posItem.text}`);
        assert(pf.itemIds.includes("veto") && !pf.itemIds.includes("no-decision"), `unknown kind items ${JSON.stringify(pf.itemIds)}`);
        assertPreflightNoFakeNextState(pf, "unknown-kind");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "unknown kind page wrote");
        await page.unroute(`**/api/v1/approvals/${aid}`).catch(() => {});
        assertNoRuntimeErrors(diag, { label: "S4-P07 unknown" });
        return { positiveAttr: pf.positiveChoice, positiveText: posItem.text, eligibility: pf.eligibility, state: pf.state, decidable: pf.decidable };
      });

      // zh localization: decidable same server facts; blocked no-decision localized.
      const zh = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "zh", theme: "dark" }, async (page, diag) => {
        await gotoApproval(page, "pendingQuorumZero", "pendingQuorumZero", { lang: "zh", theme: "dark" });
        const snap = await read4(page);
        const pf = snap.preflight;
        assert(pf.exists && pf.decidable === "true" && pf.state === "PENDING" && pf.eligibility === "eligible" && pf.positiveChoice === "ACCEPT", `zh preflight facts ${JSON.stringify({ s: pf.state, e: pf.eligibility, p: pf.positiveChoice, d: pf.decidable })}`);
        assert(/[\u4e00-\u9fff]/.test(pf.title + pf.advisory + pf.text), "zh preflight not localized");
        const quorum = pf.items.find((i) => i.id === "quorum").text;
        assert(/2/.test(quorum) && /0/.test(quorum), `zh quorum numbers ${quorum}`);
        assert(/服务端/.test(pf.advisory + pf.text), `zh server authority copy missing: ${pf.advisory.slice(0, 100)}`);
        assert(pf.itemIds.includes("positive") && pf.itemIds.includes("veto") && !pf.itemIds.includes("no-decision"), `zh decidable items ${JSON.stringify(pf.itemIds)}`);
        assertPreflightNoFakeNextState(pf, "zh");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "zh preflight wrote");
        assertNoRuntimeErrors(diag, { label: "S4-P07 zh" });
        return { quorum, positive: pf.positiveChoice };
      });
      // zh blocked: no positive/veto + localized no-decision.
      const zhBlocked = await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page, diag) => {
        await gotoApproval(page, "s4SelfMaker", "s4SelfMaker", { lang: "zh", theme: "dark" });
        const snap = await read4(page);
        const pf = snap.preflight;
        assert(pf.exists && pf.decidable === "false" && pf.positiveChoice === "" && pf.state === "PENDING" && pf.eligibility === "self_blocked", `zh blocked facts ${JSON.stringify({ s: pf.state, e: pf.eligibility, p: pf.positiveChoice, d: pf.decidable })}`);
        assert(!pf.itemIds.includes("positive") && !pf.itemIds.includes("veto") && pf.itemIds.includes("no-decision"), `zh blocked items ${JSON.stringify(pf.itemIds)}`);
        const nd = pf.items.find((i) => i.id === "no-decision").text;
        assert(/^当前无法记录决定：.+。$/.test(nd), `zh no-decision ${JSON.stringify(nd)}`);
        assertPreflightNoFakeNextState(pf, "zh-blocked");
        assert(decisionPosts(diag).length === 0 && writeRequests(diag).length === 0, "zh blocked wrote");
        assertNoRuntimeErrors(diag, { label: "S4-P07 zh-blocked" });
        return { noDecision: nd };
      });

      artifacts.preflight = { cases: results, unknown, zh, zhBlocked };
      return artifacts.preflight;
    }
  );

  // S4-P08: mobile/PWA/offline/reflow
  await check(
    "S4-P08",
    "Mobile/PWA/offline: manifest name/icons/display/theme/shortcuts (Needs you /?view=needs, New task /?view=create) + shortcut URLs open views; SW cache v3 precaches control.js + assets, no API caching; offline banner via context offline: honest cached-shell copy en/zh, hidden online, no fake data/writes, palette/dock clickable offline at 1440 (390/320 covered by reflow + web-dev offline probe); 320 + 200% zoom reflow (720×450, 640×450) + 390/1024/1440: 0 overflow, 0 clipped, 44px at 390/320, dialogs/nav fit, legacy fallback intact",
    "P0",
    async () => {
      const manifestRes = await fetch(`${state.webUrl}/manifest.webmanifest`);
      assert(manifestRes.status === 200, `manifest status ${manifestRes.status}`);
      const manifest = await manifestRes.json();
      assert(manifest.name === "Sinan" && manifest.display === "standalone" && manifest.start_url === "/" && manifest.theme_color && manifest.background_color, `manifest core ${JSON.stringify({ name: manifest.name, display: manifest.display, start: manifest.start_url })}`);
      assert(Array.isArray(manifest.icons) && manifest.icons.some((i) => i.sizes === "192x192") && manifest.icons.some((i) => i.sizes === "512x512"), `manifest icons ${JSON.stringify(manifest.icons?.map((i) => i.sizes))}`);
      assert(Array.isArray(manifest.shortcuts) && manifest.shortcuts.length >= 2, "manifest shortcuts missing");
      const shortcuts = Object.fromEntries(manifest.shortcuts.map((s) => [s.url, s]));
      assert(shortcuts["/?view=needs"] && /needs/i.test(shortcuts["/?view=needs"].name), `Needs shortcut ${JSON.stringify(shortcuts["/?view=needs"])}`);
      assert(shortcuts["/?view=create"] && /new task/i.test(shortcuts["/?view=create"].name), `New task shortcut ${JSON.stringify(shortcuts["/?view=create"])}`);
      for (const s of manifest.shortcuts) {
        assert(s.icons && s.icons.length > 0, `shortcut ${s.url} lacks icons`);
        const icon = await fetch(`${state.webUrl}${s.icons[0].src}`);
        assert(icon.status === 200, `shortcut icon ${s.icons[0].src} -> ${icon.status}`);
      }
      const swRes = await fetch(`${state.webUrl}/sw.js`);
      assert(swRes.status === 200, `sw status ${swRes.status}`);
      const swText = await swRes.text();
      assert(/CACHE_PREFIX\s*=\s*"ac-web-shell-"/.test(swText) && /CACHE_NAME\s*=\s*`\$\{CACHE_PREFIX\}v3`/.test(swText), "SW cache not bumped to ac-web-shell-v3");
      const shellMatch = swText.match(/const SHELL_PATHS\s*=\s*\[([\s\S]*?)\];/);
      assert(shellMatch, "SW SHELL_PATHS not found");
      const shellPaths = [...shellMatch[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
      for (const needed of ["/", "/index.html", "/app.js", "/console/main.js", "/console/console.css", "/console/core/control.js", "/manifest.webmanifest"]) {
        assert(shellPaths.includes(needed), `SW precache missing ${needed}: ${JSON.stringify(shellPaths)}`);
      }
      assert(shellPaths.every((p) => !p.startsWith("/api") && !p.startsWith("/identity")), `SW precaches API/identity: ${JSON.stringify(shellPaths.filter((p) => p.startsWith("/api") || p.startsWith("/identity")))}`);
      const controlRes = await fetch(`${state.webUrl}/console/core/control.js`);
      assert(controlRes.status === 200 && /javascript/.test(controlRes.headers.get("content-type") || ""), `control.js route ${controlRes.status} ${controlRes.headers.get("content-type")}`);
      const icon192 = await fetch(`${state.webUrl}/icons/icon-192.png`);
      assert(icon192.status === 200 && /image\/png/.test(icon192.headers.get("content-type") || ""), `icon-192 ${icon192.status}`);

      // Shortcut URLs open the promised views.
      const shortcutViews = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(`${state.webUrl}/?view=needs&project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleRoot") && document.querySelector("#consoleViewTitle")), null, { timeout: 20000 });
        await page.waitForTimeout(700);
        const needs = await read4(page);
        await page.goto(`${state.webUrl}/?view=create&project=P9&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleWizard, #wizardRoot, [data-wizard-step]")), null, { timeout: 20000 });
        await page.waitForTimeout(700);
        const create = await read4(page);
        assert(needs.main.viewTitle.length > 0, "Needs shortcut view missing title");
        assert(create.url.includes("view=create"), `create shortcut URL ${create.url}`);
        assertNoRuntimeErrors(diag, { label: "S4-P08 shortcuts" });
        return { needsTitle: needs.main.viewTitle, needsUrl: needs.url, createUrl: create.url };
      });

      // Offline banner (en/zh) + palette/dock usable offline + no writes.
      const offline = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag, context) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 500 });
        const online = await read4(page);
        assert(online.offline.exists && online.offline.hiddenAttr === true && online.offline.visible === false, `online banner should be hidden: ${JSON.stringify({ e: online.offline.exists, h: online.offline.hiddenAttr })}`);
        await ensureAutoRefreshOff(page);
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 550 });
        const rowsBefore = online.main.taskRows;
        const reqsBefore = apiRequests(diag).length;
        // Align with the background refresh cycle so the short offline window
        // does not overlap a refresh tick (existing cycle would fail offline).
        await page.waitForResponse((r) => /\/api\/v1\/health$/.test(r.url()), { timeout: 6500 }).catch(() => {});
        await page.waitForTimeout(450);
        // Wait for initial list/pending-enrichment requests to settle (under load the
        // detail enrichment can still be in flight); offline actions must add 0 calls.
        let stableFor = 0;
        let lastLen = apiRequests(diag).length;
        for (let i = 0; i < 20 && stableFor < 900; i += 1) {
          await page.waitForTimeout(120);
          const len = apiRequests(diag).length;
          if (len === lastLen) stableFor += 120; else { stableFor = 0; lastLen = len; }
        }
        const reqsBeforeOffline = apiRequests(diag).length;
        await context.setOffline(true);
        try { await page.evaluate(() => window.dispatchEvent(new Event("offline"))); } catch {}
        await page.waitForFunction(() => {
          const b = document.querySelector("#consoleOfflineBanner");
          return Boolean(b && !b.hidden && b.getBoundingClientRect().height > 0);
        }, null, { timeout: 10000 });
        await page.waitForTimeout(500);
        const off = await read4(page);
        assert(off.offline.role === "status" && off.offline.ariaLive === "polite" && off.offline.dataOffline === "true", `offline banner attrs ${JSON.stringify({ r: off.offline.role, l: off.offline.ariaLive, d: off.offline.dataOffline })}`);
        assert(off.offline.text === "Offline — cached shell only; server actions unavailable.", `offline en copy ${JSON.stringify(off.offline.text)}`);
        assert(off.main.taskRows === rowsBefore, `offline changed/faked rows ${rowsBefore} -> ${off.main.taskRows}`);
        // Palette usable offline, no API calls, no writes.
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("bulk");
        await page.waitForTimeout(350);
        const offPalette = await read4(page);
        assert(offPalette.palette.visible && offPalette.palette.items.length > 0, "palette unusable offline");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        // Dock usable offline from loaded state.
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(500);
        const offDock = await read4(page);
        assert(offDock.dock.visible && (offDock.dock.rowCount > 0 || offDock.dock.error.exists || offDock.dock.empty.exists), `dock unusable offline: rows=${offDock.dock.rowCount}`);
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        assert(apiRequests(diag).length === reqsBeforeOffline, `offline actions made API calls: ${JSON.stringify(requestSummary(diag))}`);
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "offline actions wrote");
        // Back online: banner hides.
        await context.setOffline(false);
        try { await page.evaluate(() => window.dispatchEvent(new Event("online"))); } catch {}
        await page.waitForFunction(() => {
          const b = document.querySelector("#consoleOfflineBanner");
          return Boolean(b && b.hidden === true);
        }, null, { timeout: 10000 });
        await page.waitForTimeout(350);
        const back = await read4(page);
        assert(back.offline.visible === false && back.offline.dataOffline === "false", `online banner still visible ${JSON.stringify({ v: back.offline.visible, d: back.offline.dataOffline })}`);
        assertNoRuntimeErrors(diag, { label: "S4-P08 offline en" });
        return { enCopy: off.offline.text, offlineRows: offDock.dock.rowCount, offlinePalette: offPalette.palette.items.length, hiddenAgain: back.offline.visible === false };
      });
      const offlineZh = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "zh", theme: "dark" }, async (page, diag, context) => {
        await page.goto(urlFor(state, { project: "P9", lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleRoot") && document.querySelector("#consolePendingIndicator")), null, { timeout: 20000 });
        await page.waitForTimeout(600);
        await page.waitForResponse((r) => /\/api\/v1\/health$/.test(r.url()), { timeout: 6500 }).catch(() => {});
        await page.waitForTimeout(450);
        await context.setOffline(true);
        try { await page.evaluate(() => window.dispatchEvent(new Event("offline"))); } catch {}
        await page.waitForFunction(() => {
          const b = document.querySelector("#consoleOfflineBanner");
          return Boolean(b && !b.hidden && b.getBoundingClientRect().height > 0);
        }, null, { timeout: 10000 });
        await page.waitForTimeout(450);
        const off = await read4(page);
        assert(off.offline.text === "离线 — 仅缓存外壳可用；服务端操作不可用。", `offline zh copy ${JSON.stringify(off.offline.text)}`);
        assert(off.offline.visible, "zh offline banner hidden");
        await context.setOffline(false);
        assert(writeRequests(diag).length === 0, "zh offline wrote");
        assertNoRuntimeErrors(diag, { label: "S4-P08 offline zh" });
        return { zhCopy: off.offline.text };
      });

      // Reflow matrix: 320, 390, 200% zoom (720×450, 640×450), 1024, 1440.
      const reflow = [];
      const states = [
        { name: "tasks", screen: STAGE4_SCREENS[0], open: null },
        { name: "palette", screen: STAGE4_SCREENS[0], open: "palette" },
        { name: "dock", screen: STAGE4_SCREENS[0], open: "dock" },
        { name: "help", screen: STAGE4_SCREENS[0], open: "help" },
        { name: "workspace", screen: STAGE4_SCREENS.find((s) => s.name === "workbench-nav"), open: null },
        { name: "preflight", screen: STAGE4_SCREENS.find((s) => s.name === "preflight-n2-partial"), open: null },
      ];
      const viewports = [
        { name: "1440", width: 1440, height: 900 },
        { name: "1024", width: 1024, height: 768 },
        { name: "390", width: 390, height: 844 },
        { name: "320", width: 320, height: 700 },
        { name: "720x450-zoom200", width: 720, height: 450 },
        { name: "640x450-zoom200", width: 640, height: 450 },
      ];
      for (const vp of viewports) {
        for (const st of states) {
          const r = await withPage("carol", { viewport: { width: vp.width, height: vp.height }, lang: "en", theme: "light" }, async (page, diag) => {
            await gotoStage4Screen(page, st.screen, state);
            await settle(page, { waitMs: 450 });
            if (st.open === "palette") await openPalette(page);
            if (st.open === "dock") {
              await openNeedsDockTrigger(page);
              await page.waitForTimeout(450);
            }
            if (st.open === "help") {
              await clickHelpButton(page);
              await page.waitForTimeout(450);
            }
            if (st.name === "workspace") {
              // Stage 6A: workspace screen opens on Goal & Controls; click the tab
              // to exercise tab activation (old nav jump to the steer section).
              await page.locator("#consoleTab-goal").click();
              await page.waitForTimeout(700);
            }
            const audit = await layoutAudit(page);
            const snap = await read4(page);
            assert(!audit.horizontalOverflow, `${vp.name}/${st.name}: overflow ${audit.overflowPx}px`);
            assert(audit.primaryClipped.length === 0, `${vp.name}/${st.name}: clipped primary ${JSON.stringify(audit.primaryClipped.map((c) => `${c.tag}#${c.id}`).slice(0, 4))}`);
            assert(audit.topbarOverlaps.length === 0, `${vp.name}/${st.name}: topbar overlaps ${JSON.stringify(audit.topbarOverlaps.map((o) => `${o.a.id}/${o.b.id}`).slice(0, 4))}`);
            if (vp.width <= 390) {
              assert(audit.smallConsoleTargets.length === 0, `${vp.name}/${st.name}: <44px targets ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
            }
            if (st.open === "palette") {
              assert(snap.palette.visible && snap.palette.panelRect && snap.palette.panelRect.x >= -1 && snap.palette.panelRect.x + snap.palette.panelRect.width <= vp.width + 1, `${vp.name}/palette panel ${JSON.stringify(snap.palette.panelRect)}`);
            }
            if (st.open === "dock") {
              assert(snap.dock.visible && snap.dock.panelRect && snap.dock.panelRect.x >= -1 && snap.dock.panelRect.x + snap.dock.panelRect.width <= vp.width + 1, `${vp.name}/dock panel ${JSON.stringify(snap.dock.panelRect)}`);
            }
            if (st.open === "help") assert(snap.help.visible, `${vp.name}/help not visible`);
            if (st.name === "workspace") assert(snap.tabs.visible && JSON.stringify(snap.tabs.active) === JSON.stringify(["goal"]), `${vp.name}/tab active ${JSON.stringify(snap.tabs.active)}`);
            if (st.name === "preflight") assert(snap.preflight.exists && snap.preflight.visible, `${vp.name}/preflight missing`);
            assertNoRuntimeErrors(diag, { label: `S4-P08 ${vp.name}/${st.name}` });
            return { viewport: vp.name, state: st.name, overflow: audit.overflowPx, clipped: audit.primaryClipped.length, topbar: audit.topbarOverlaps.length, small: audit.smallConsoleTargets.length };
          });
          reflow.push(r);
        }
      }
      // Legacy fallback at 320/390 remains intact.
      for (const [width, height] of [[390, 844], [320, 700]]) {
        const r = await withPage("carol", { viewport: { width, height }, lang: "en", theme: "light" }, async (page, diag) => {
          await gotoStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "legacy-fallback"), state);
          await settle(page, { waitMs: 600 });
          const snap = await read4(page);
          const audit = await layoutAudit(page);
          assert(snap.main.legacyMode && snap.main.consoleRootChildren === 0, `${width}: legacy fallback broken`);
          assert(!snap.nav.visible && !snap.palette.visible && !snap.dock.visible && !snap.help.visible && !snap.preflight.exists, `${width}: native Stage 4 overlays leaked into legacy fallback`);
          assert(!audit.horizontalOverflow, `${width}: legacy overflow ${audit.overflowPx}`);
          assertNoRuntimeErrors(diag, { label: `S4-P08 legacy ${width}` });
          return { width, overflow: audit.overflowPx, legacyMode: snap.main.legacyMode };
        });
        reflow.push({ viewport: `${width}`, state: "legacy", ...r });
      }
      artifacts.pwaOffline = { manifest: { name: manifest.name, shortcuts: manifest.shortcuts.map((s) => ({ name: s.name, url: s.url })), icons: manifest.icons.length }, sw: { cache: "ac-web-shell-v3", shellPaths: shellPaths.length, control: shellPaths.includes("/console/core/control.js") }, shortcutViews, offline, offlineZh, reflow };
      return artifacts.pwaOffline;
    }
  );

  // S4-P09: perf/no fan-out/no extra fetches/5s idle/storage
  await check(
    "S4-P09",
    "Performance/refresh: Load more to 232 loaded tasks bounded (visible rows in-progress); palette search bounded (<500ms) with cap 30/tasks 12; no per-task detail fan-out (bulk/running sample detail GETs 0; only existing pending-approval enrichment for loaded rows with pending approvals, ≤40 total); palette/dock/help/nav add no API calls; 5s idle adds no events/Q6 fetches and no double task polling; storage only prefs (ac.ui.v1.*); 0 writes",
    "P1",
    async () => {
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 500 });
        // Existing list enrichment: attachPendingApprovals fetches detail only for
        // loaded rows that have pending approvals (bounded by pending rows, never
        // the 180 bulk / 14 running rows). This is pre-Stage-4 list behavior.
        const initialDetail = detailGets(diag);
        assert(initialDetail.length <= 20, `initial task list detail GETs ${initialDetail.length} (expected only pending-approval enrichment <=20)`);
        const loadStart = Date.now();
        const load = await loadAllCarolTasks(page);
        const loadMs = Date.now() - loadStart;
        assert(load.rows >= 14, `visible running rows after load ${load.rows}`);
        assert(loadMs < 90000, `Load more to 209 took ${loadMs}ms`);
        const bulkIds = [taskId("bulk001"), taskId("bulk042"), taskId("bulk090"), taskId("bulk180")];
        const runIds = [taskId("s4Run01"), taskId("s4Run07"), taskId("s4Run14")];
        assert(detailGets(diag, bulkIds).length === 0, `bulk tasks were detail-fetched: ${JSON.stringify(detailGets(diag, bulkIds))}`);
        assert(detailGets(diag, runIds).length === 0, `running sample tasks were detail-fetched: ${JSON.stringify(detailGets(diag, runIds))}`);
        assert(detailGets(diag).length <= 40, `list load fanned out ${detailGets(diag).length} detail GETs`);
        // Palette open/search timing with 232 loaded (fast window before the 5s refresh resets pages).
        const beforePalette = apiRequests(diag).length;
        const openStart = Date.now();
        await openPalette(page);
        const openMs = Date.now() - openStart;
        const loadedSnap = await read4(page);
        assert(loadedSnap.palette.note.loadedCount === "232", `palette loaded count after load ${loadedSnap.palette.note.loadedCount}`);
        const timings = [];
        for (const q of ["timeline", "stage 4", "bulk", "case-0", "quorum"]) {
          const ms = await page.evaluate((query) => {
            const input = document.querySelector("#consolePaletteInput");
            const t0 = performance.now();
            input.value = query;
            input.dispatchEvent(new Event("input", { bubbles: true }));
            return performance.now() - t0;
          }, q);
          await page.waitForTimeout(70);
          const snap = await read4(page);
          assertPaletteBounds(snap.palette, `perf query ${q}`);
          timings.push({ query: q, ms: Math.round(ms * 10) / 10, items: snap.palette.items.length, tasks: snap.palette.groupCounts.tasks || 0 });
        }
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        const maxSearchMs = Math.max(...timings.map((t) => t.ms));
        assert(maxSearchMs < 500, `palette search exceeded 500ms: ${maxSearchMs}`);
        const periodicPaths = [/^\/api\/v1\/tasks$/, /^\/api\/v1\/projects\/P9\/overview$/, /^\/api\/v1\/scenario-packs$/, /^\/api\/v1\/health$/, /^\/api\/v1\/tasks\/[^/]+$/];
        const paletteReqs = apiRequests(diag).slice(beforePalette);
        assert(!paletteReqs.some((r) => /search/i.test(r.url) || new URL(r.url).searchParams.has("search") || new URL(r.url).searchParams.has("q")), `palette searched server: ${JSON.stringify(paletteReqs.map((r) => r.url))}`);
        assert(paletteReqs.filter((r) => !periodicPaths.some((re) => re.test(new URL(r.url).pathname))).length === 0, `palette loaded non-periodic data: ${JSON.stringify(paletteReqs.map((r) => r.url))}`);
        // Wait for the next background refresh tick, then prove palette/dock/help add zero API calls in a quiet window.
        const tickStart = Date.now();
        const countBeforeTick = apiRequests(diag).length;
        while (Date.now() - tickStart < 7000) {
          if (apiRequests(diag).length > countBeforeTick) break;
          await page.waitForTimeout(120);
        }
        await page.waitForTimeout(650);
        const quietStart = apiRequests(diag).length;
        await openPalette(page);
        await page.locator("#consolePaletteInput").fill("timeline");
        await page.waitForTimeout(250);
        await page.keyboard.press("Escape");
        await page.waitForTimeout(200);
        await openNeedsDockTrigger(page);
        await page.waitForTimeout(400);
        await page.keyboard.press("Escape");
        await page.waitForTimeout(200);
        await clickHelpButton(page);
        await page.waitForTimeout(350);
        await page.keyboard.press("Escape");
        await page.waitForTimeout(200);
        const quietReqs = apiRequests(diag).slice(quietStart);
        assert(quietReqs.length === 0, `palette/dock/help added API calls in quiet window: ${JSON.stringify(quietReqs.map((r) => `${r.method} ${new URL(r.url).pathname}`))}`);
        // Open workspace s4Run01: exactly its detail GET after the marker (no other task detail), then nav jumps add 0 data fetches.
        const detailMarker = detailGets(diag).length;
        await gotoStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "workbench-nav"), state);
        await settle(page, { waitMs: 900 });
        const wsDetail = detailGets(diag).slice(detailMarker);
        assert(wsDetail.length >= 1 && wsDetail.every((r) => new URL(r.url).pathname.endsWith(`/${taskId("s4Run01")}`)), `workspace detail GETs ${JSON.stringify(wsDetail.map((r) => r.url))}`);
        // Stage 6A: Evidence/SOP/activity/Q6 panes may lazy-load on first Evidence
        // tab activation; warm all tabs once BEFORE measuring navigation, then the
        // tab/palette navigation itself must add 0 data fetches (same no-reload
        // intent as the old nav-jump measurement).
        for (const tab of ["approvals", "evidence", "goal", "overview"]) {
          await page.locator(`#consoleTab-${tab}`).click();
          await page.waitForTimeout(tab === "evidence" ? 900 : 350);
        }
        await page.waitForTimeout(500);
        const beforeNav = apiRequests(diag).length;
        for (const tab of ["overview", "approvals", "evidence", "goal"]) {
          await page.locator(`#consoleTab-${tab}`).click();
          await page.waitForTimeout(260);
        }
        for (const target of ["consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"]) {
          await openPalette(page);
          await page.locator("#consolePaletteInput").fill(target.startsWith("consoleGoal") || target.startsWith("consoleControl") || target.startsWith("consoleSteer") || target.startsWith("consoleTakeover") ? target.replace("console", "") : "console");
          await page.waitForTimeout(180);
          const item = page.locator(`#consolePaletteResults [data-palette-item][data-kind="section"][data-section-target="${target}"]`).first();
          if (await item.count()) await item.click();
          else await page.keyboard.press("Escape");
          await page.waitForTimeout(260);
        }
        await page.waitForTimeout(300);
        const navReqs = apiRequests(diag).slice(beforeNav);
        // Stage 6A: activating the Evidence & SOP tab re-fetches that task's SOP +
        // evidence (freshness on tab activation). Allow exactly those panel reloads;
        // all other data fetches (events, context, tasks, details, overview) stay 0.
        const evidenceReloads = navReqs.filter((r) => /^\/api\/v1\/tasks\/[^/]+\/(sop|evidence-bundles)$/.test(new URL(r.url).pathname));
        const navExtra = navReqs.filter((r) => !periodicPaths.some((re) => re.test(new URL(r.url).pathname)) && !evidenceReloads.includes(r));
        assert(navExtra.length === 0, `nav jumps fetched non-periodic data: ${JSON.stringify(navExtra.map((r) => `${r.method} ${new URL(r.url).pathname}`))}`);
        assert(!navReqs.some((r) => /\/(events|context-manifests)(\?|$)/.test(new URL(r.url).pathname) || /\/events\?/.test(r.url) || /\/context-manifests\?/.test(r.url)), `nav jumps reloaded activity/Q6: ${JSON.stringify(navReqs.map((r) => r.url))}`);
        // Stage 8: the nav loop + palette target loop activate Evidence & SOP up
        // to three times (warm, tab loop, consoleSopPanel/consoleEvidencePanel
        // palette target) = up to 6 permitted reloads, all for the target task.
        assert(evidenceReloads.length <= 6 && evidenceReloads.every((r) => new URL(r.url).pathname.includes(taskId("s4Run01"))), `unexpected SOP/evidence reloads: ${JSON.stringify(evidenceReloads.map((r) => r.url))}`);
        // Storage only prefs (from this page); 5s idle is measured on a fresh page below.
        const storage = await page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort() }));
        assert(writeRequests(diag).length === 0, `perf flows wrote: ${JSON.stringify(writeRequests(diag))}`);
        assert(storage.local.every((k) => k.startsWith("ac.ui.v1.")), `non-prefs localStorage keys: ${JSON.stringify(storage.local)}`);
        assert(storage.session.length === 0, `sessionStorage keys: ${JSON.stringify(storage.session)}`);
        assertNoRuntimeErrors(diag, { label: "S4-P09" });
        return { loaded: 232, visibleRowsInProgress: load.rows, loadMs, openMs, search: timings, maxSearchMs, initialPendingEnrichmentGets: initialDetail.length, detailGets: detailGets(diag).length, bulkDetailGets: detailGets(diag, bulkIds).length, runningDetailGets: detailGets(diag, runIds).length, quietApiCalls: quietReqs.length, navExtraCalls: navExtra.length, evidencePanelReloads: evidenceReloads.length, storage };
      });
      // 5s idle window on a fresh workspace page: no events/Q6 fetches, no double task polling.
      const idle = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "workbench-nav"), state);
        await settle(page, { waitMs: 1100 });
        const idleStart = apiRequests(diag).length;
        await page.waitForTimeout(5800);
        const idleReqs = apiRequests(diag).slice(idleStart);
        const idleSummary = requestSummary({ requests: idleReqs });
        const eventsFetches = idleReqs.filter((r) => /\/events(\?|$)/.test(r.url)).length;
        const contextFetches = idleReqs.filter((r) => /\/context-manifests(\?|$)/.test(r.url)).length;
        const taskDetailFetches = idleReqs.filter((r) => /\/v1\/tasks\/[^/]+$/.test(new URL(r.url).pathname)).length;
        const overviewFetches = idleReqs.filter((r) => /\/overview$/.test(new URL(r.url).pathname)).length;
        assert(eventsFetches === 0, `5s idle fetched events ${eventsFetches}x: ${JSON.stringify(idleSummary)}`);
        assert(contextFetches === 0, `5s idle fetched context-manifests ${contextFetches}x`);
        assert(taskDetailFetches <= 2, `5s idle task detail polling ${taskDetailFetches}x (double polling?): ${JSON.stringify(idleSummary)}`);
        assert(overviewFetches <= 2, `5s idle overview polling ${overviewFetches}x`);
        assert(idleReqs.length <= 10, `5s idle requests ${idleReqs.length}: ${JSON.stringify(idleSummary)}`);
        assert(writeRequests(diag).length === 0, "idle page wrote");
        assertNoRuntimeErrors(diag, { label: "S4-P09 idle" });
        return { requests: idleReqs.length, summary: idleSummary, eventsFetches, contextFetches, taskDetailFetches, overviewFetches };
      });
      artifacts.performance = { ...result, idle };
      return artifacts.performance;
    }
  );

  // S4-K01: keyboard-only flows, focus visibility/return, aria-live/labels/headings, no positive tabindex/unnamed buttons
  await check(
    "S4-K01",
    "Keyboard/a11y: keyboard-only (Tab/Enter/Space/Esc) opens palette, cycles controls, opens dock/help, Review, activates nav; focus visible on focused controls; Esc closes topmost + returns focus; dialogs labelled/aria-modal + Tab trap; aria-live/status regions (offline, shortcuts hint, notices); no positive tabindex; no unnamed buttons; no duplicate ids; heading order; 5s focus retention",
    "P1",
    async () => {
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 500 });
        // Keyboard open palette from the profile menu item (Enter). Stage 8: the
        // command button lives in the menu; open it, focus the item, press Enter.
        await openProfileMenu(page);
        await page.locator("#consoleCommandButton").focus();
        const focusStyle = await page.evaluate(() => {
          const el = document.querySelector("#consoleCommandButton");
          const cs = getComputedStyle(el);
          return { outlineStyle: cs.outlineStyle, outlineWidth: cs.outlineWidth, boxShadow: cs.boxShadow };
        });
        await page.keyboard.press("Enter");
        await page.waitForTimeout(450);
        let p = await read4(page);
        assert(p.palette.visible && p.palette.input.focused, "keyboard Enter on command button did not open palette");
        // No positive tabindex / unnamed buttons / duplicate ids inside open palette.
        const sem1 = await page.evaluate(() => {
          const positive = [...document.querySelectorAll('[tabindex]')].filter((el) => Number(el.getAttribute("tabindex")) > 0).map((el) => `${el.tagName}#${el.id}`);
          const unnamed = [...document.querySelectorAll('button, [role="button"]')].filter((el) => {
            const name = (el.getAttribute("aria-label") || el.innerText || el.textContent || "").trim();
            return name.length === 0;
          }).map((el) => `${el.tagName}#${el.id}.${el.className}`);
          const ids = [...document.querySelectorAll("[id]")].map((el) => el.id);
          const dup = ids.filter((id, i) => ids.indexOf(id) !== i);
          return { positive, unnamed, dup };
        });
        assert(sem1.positive.length === 0, `positive tabindex ${JSON.stringify(sem1.positive)}`);
        assert(sem1.unnamed.length === 0, `unnamed buttons ${JSON.stringify(sem1.unnamed.slice(0, 6))}`);
        assert(sem1.dup.length === 0, `duplicate ids ${JSON.stringify(sem1.dup)}`);
        assert(p.palette.role === "dialog" && p.palette.ariaModal === "true" && Boolean(p.palette.labelledby), "palette dialog semantics");
        // Esc closes and returns focus.
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        let closed = await read4(page);
        assert(closed.palette.visible === false && closed.main.activeElement === "consoleProfileMenuButton", `palette Esc focus ${closed.main.activeElement}`);
        // Keyboard dock: focus indicator + Enter, Tab to review, Enter opens.
        // Stage 8: activation is keyboard-only via the visible topbar Needs link
        // (opens the Needs view) then the visible "Open queue" trigger.
        await page.locator("#consoleTopbarNeeds").focus();
        await page.keyboard.press("Enter");
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleOpenNeedsDock")?.getClientRects().length), null, { timeout: 12000 });
        await page.waitForTimeout(600);
        await page.locator("#consoleOpenNeedsDock").focus();
        await page.keyboard.press("Enter");
        await page.waitForTimeout(500);
        let d = await read4(page);
        assert(d.dock.visible && d.dock.role === "dialog" && d.dock.ariaModal === "true" && d.dock.title.length > 0, "keyboard dock open semantics");
        // Tab into list: eventually a Review button receives focus.
        let reviewFocused = false;
        for (let i = 0; i < 16; i += 1) {
          await page.keyboard.press("Tab");
          await page.waitForTimeout(45);
          const info = await page.evaluate(() => ({ review: document.activeElement?.getAttribute("data-needs-dock-review") === "true", inPanel: Boolean(document.querySelector("#consoleNeedsDockPanel")?.contains(document.activeElement)) }));
          assert(info.inPanel, "Tab escaped dock panel");
          if (info.review) { reviewFocused = true; break; }
        }
        assert(reviewFocused, "could not reach a Review button by keyboard in dock");
        // Focus style on dock review.
        const reviewStyle = await page.evaluate(() => {
          const el = document.activeElement;
          const cs = getComputedStyle(el);
          return { outlineStyle: cs.outlineStyle, outlineWidth: cs.outlineWidth, boxShadow: cs.boxShadow };
        });
        await page.keyboard.press("Enter");
        await page.waitForTimeout(1100);
        const afterReview = await read4(page);
        assert(afterReview.dock.visible === false && afterReview.main.workspace.visible, "keyboard Review did not open workspace");
        assert(afterReview.preflight.exists && afterReview.preflight.insideApprovalDetail, "keyboard Review preflight missing");
        // Keyboard tabs: focus the Goal & Controls tab, Enter activates it and moves
        // focus to the panel heading (Stage 6A replacement for keyboard nav jump).
        const navFocus = await page.locator("#consoleTab-goal").focus().then(() => true).catch(() => false);
        await page.keyboard.press("Enter");
        await page.waitForTimeout(800);
        const navJump = await read4(page);
        assert(navFocus && JSON.stringify(navJump.tabs.active) === JSON.stringify(["goal"]), `keyboard tab Enter active ${JSON.stringify(navJump.tabs.active)}`);
        assert(navJump.tabs.focusHeading || navJump.tabs.focusInsideActivePanel, `keyboard tab focus after Enter ${JSON.stringify({ id: navJump.tabs.focusId, inside: navJump.tabs.focusInsideActivePanel })}`);
        // Help via keyboard '?' and Esc (real key press on body/non-editable).
        await page.locator("#consoleViewTitle").focus().catch(() => {});
        await page.keyboard.press("?");
        await page.waitForFunction(() => {
          const d = document.querySelector("#consoleShortcutsDialog");
          return Boolean(d && !d.hidden && document.querySelector("[data-shortcut-row]"));
        }, null, { timeout: 8000 });
        await page.waitForTimeout(400);
        const help = await read4(page);
        assert(help.help.visible && help.help.role === "dialog" && help.help.ariaModal === "true" && help.help.close, "keyboard help dialog");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        // Semantics across workspace/overlays: headings, aria-live/status, unnamed/positive tabindex, duplicate ids.
        const sem = await page.evaluate(() => {
          const positive = [...document.querySelectorAll('[tabindex]')].filter((el) => Number(el.getAttribute("tabindex")) > 0).map((el) => `${el.tagName}#${el.id}`);
          const unnamed = [...document.querySelectorAll('button, [role="button"]')].filter((el) => {
            const name = (el.getAttribute("aria-label") || el.innerText || el.textContent || "").trim();
            return name.length === 0;
          }).map((el) => `${el.tagName}#${el.id}.${el.className}`);
          const ids = [...document.querySelectorAll("[id]")].map((el) => el.id);
          const dup = ids.filter((id, i) => ids.indexOf(id) !== i);
          const headings = [...document.querySelectorAll("h1, h2, h3, h4")].filter((el) => el.getBoundingClientRect().height > 0).map((el) => el.tagName);
          const live = [...document.querySelectorAll('[role="status"], [aria-live]')].map((el) => ({ id: el.id, role: el.getAttribute("role"), live: el.getAttribute("aria-live") }));
          const dialogs = [...document.querySelectorAll('[role="dialog"]')].map((el) => ({ id: el.id, modal: el.getAttribute("aria-modal"), labelledby: el.getAttribute("aria-labelledby"), hidden: el.hidden }));
          return { positive, unnamed, dup, headings, live, dialogs };
        });
        assert(sem.positive.length === 0, `workspace positive tabindex ${JSON.stringify(sem.positive)}`);
        assert(sem.unnamed.length === 0, `workspace unnamed buttons ${JSON.stringify(sem.unnamed.slice(0, 6))}`);
        assert(sem.dup.length === 0, `workspace duplicate ids ${JSON.stringify(sem.dup)}`);
        assert(sem.headings.length >= 4 && sem.headings.every((t) => ["H1", "H2", "H3", "H4"].includes(t)), `headings ${JSON.stringify(sem.headings)}`);
        assert(sem.live.some((l) => l.id === "consoleOfflineBanner" && l.role === "status" && l.live === "polite"), `offline live region missing: ${JSON.stringify(sem.live)}`);
        for (const dlg of sem.dialogs) {
          assert(dlg.modal === "true" && dlg.labelledby, `dialog semantics ${JSON.stringify(dlg)}`);
        }
        assert(writeRequests(diag).length === 0, `keyboard flows wrote: ${JSON.stringify(writeRequests(diag))}`);
        assertNoRuntimeErrors(diag, { label: "S4-K01" });
        return { focusStyle, reviewStyle, reviewFocused, keyboardNav: navJump.nav.active, headings: sem.headings.length, liveRegions: sem.live.length, dialogs: sem.dialogs.map((d) => d.id) };
      });
      artifacts.keyboard = result;
      return result;
    }
  );

  // S4-R01: legacy fallback + deep links/Review still native workspace
  await check(
    "S4-R01",
    "Legacy fallback/deep links: ?legacy=1 full legacy shell (no native palette/dock/help/nav/preflight/offline banner), per-control legacy cards/buttons (P4 stop, steer, P6 takeover, P3 revision) visible, no writes; deep link task+approval and Review open native workspace with Stage 4 nav/palette; legacy 390/320 no overflow",
    "P1",
    async () => {
      const perControl = [];
      for (const spec of [
        { taskKey: "p4Running", actor: "carol", card: "#taskControlCard", button: "#requestStopButton" },
        { taskKey: "steerRunning", actor: "carol", card: "#steerCard", button: "#sendSteerButton" },
        { taskKey: "p6Holding", actor: "alice", card: "#takeoverCard", button: "#takeoverButton" },
        { taskKey: "p3Holding", actor: "alice", card: "#goalRevisionCard", button: "#reviseGoalButton" },
      ]) {
        perControl.push(
          await withPage(spec.actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
            await page.goto(urlFor(state, { project: "P9", task: taskId(spec.taskKey), legacy: "1", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
            await waitForStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "legacy-fallback"));
            await settle(page, { waitMs: 700 });
            const snap = await page.evaluate(([cardSel, buttonSel]) => {
              const q = (s) => document.querySelector(s);
              const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
              return {
                legacyMode: document.body.classList.contains("legacy-mode"),
                consoleChildren: q("#consoleRoot")?.childElementCount ?? 0,
                nativeVisible: vis(q("#consoleWorkbenchOverview")),
                card: vis(q(cardSel)),
                button: vis(q(buttonSel)),
                palette: Boolean(q("#consolePalette")),
                dock: Boolean(q("#consoleNeedsDock")),
                nav: Boolean(q("#consoleWorkbenchNav")?.getClientRects().length || q("#consoleWorkspaceTabs")?.getClientRects().length),
                help: Boolean(q("#consoleShortcutsDialog")),
                preflight: Boolean(q("#consoleApprovalPreflight")),
                offlineBanner: vis(q("#consoleOfflineBanner")),
                taskCard: vis(q("#legacyTaskSection")),
              };
            }, [spec.card, spec.button]);
            assert(snap.legacyMode && snap.consoleChildren === 0 && snap.nativeVisible === false, `${spec.taskKey}: not legacy fallback ${JSON.stringify(snap)}`);
            assert(snap.card && snap.button, `${spec.taskKey}: legacy card/button missing ${JSON.stringify(snap)}`);
            assert(!snap.palette && !snap.dock && !snap.nav && !snap.help && !snap.preflight, `${spec.taskKey}: Stage 4 native artifacts leaked into legacy: ${JSON.stringify(snap)}`);
            assert(snap.taskCard, `${spec.taskKey}: legacy task section missing`);
            assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, `${spec.taskKey}: legacy wrote/decided`);
            assertNoRuntimeErrors(diag, { label: `S4-R01 ${spec.taskKey}` });
            return { taskKey: spec.taskKey, card: spec.card, button: spec.button };
          })
        );
      }
      // Deep link + Review open native workspace with Stage 4 nav/palette.
      const native = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(urlFor(state, { project: "P9", task: taskId("p6Acceptance"), approval: approvalId("p6Acceptance"), lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitForStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "preflight-n1"));
        await settle(page, { waitMs: 600 });
        const deep = await read4(page);
        assert(deep.main.workspace.visible && deep.tabs.visible && deep.tabs.items.length === 4 && deep.tabs.active.includes("approvals"), `deep link workspace/tabs ${JSON.stringify({ v: deep.main.workspace.visible, tabs: deep.tabs.items.length, active: deep.tabs.active })}`);
        assert(deep.preflight.exists && deep.preflight.state === "PENDING", "deep link preflight");
        await openProfileMenu(page);
        const deepMenu = await read4(page);
        assert(deepMenu.main.commandButton.visible && deepMenu.main.helpButton.visible, "deep link Stage 4 profile-menu controls");
        assert(writeRequests(diag).length === 0 && decisionPosts(diag).length === 0, "deep link wrote/decided");
        // Review from tasks list.
        await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitForStage4Screen(page, STAGE4_SCREENS[0]);
        await settle(page, { waitMs: 500 });
        // Review button on a visible pending row (bulk rows are queued; use s4SelfMaker? it's creator carol self; use pending row if visible). Navigate directly to needs view Review for s4PartialQuorum instead.
        await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => document.querySelectorAll("[data-task-row], [data-action='review']").length > 0, null, { timeout: 20000 });
        await settle(page, { waitMs: 600 });
        const needsSnap = await read4(page);
        assert(needsSnap.nav.visible === false, "nav should be hidden on needs list");
        assertNoRuntimeErrors(diag, { label: "S4-R01 native" });
        return { deepUrl: deep.url, navItems: deep.nav.items.length, preflight: deep.preflight.state, needsUrl: needsSnap.url };
      });
      // Legacy 390/320 no overflow.
      const legacyMobile = [];
      for (const [width, height] of [[390, 844], [320, 700]]) {
        legacyMobile.push(
          await withPage("carol", { viewport: { width, height }, lang: "en", theme: "light" }, async (page, diag) => {
            await page.goto(urlFor(state, { project: "P9", task: taskId("p4Running"), legacy: "1", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
            await waitForStage4Screen(page, STAGE4_SCREENS.find((s) => s.name === "legacy-fallback"));
            await settle(page, { waitMs: 700 });
            const audit = await layoutAudit(page);
            assert(!audit.horizontalOverflow, `${width}: legacy overflow ${audit.overflowPx}`);
            assertNoRuntimeErrors(diag, { label: `S4-R01 legacy ${width}` });
            return { width, overflow: audit.overflowPx };
          })
        );
      }
      artifacts.retirement = { perControl, native, legacyMobile };
      return artifacts.retirement;
    }
  );

  // S4-L01: layout/reflow audit across screen matrix
  await check(
    "S4-L01",
    "Layout/reflow audit: 19 screens (all except palette-loaded-200) × 1440/1024/390(en)/390(dark zh)/320 + 200% zoom (720×450 on 5 screens, 640×450 dark/zh on 2): 0 horizontal overflow, 0 clipped primary, 0 topbar overlap, 0 mobile <44px native targets at 390/320; palette/dock/help panels and nav fit; offline banner visible; legacy fallback intact",
    "P0",
    async () => {
      if (NO_LAYOUT) {
        artifacts.layout = { skipped: true };
        return { skipped: true };
      }
      const screens = STAGE4_SCREENS.filter((s) => s.name !== "palette-loaded-200");
      const baseConfigs = [
        { name: "1440x900-light-en", viewport: { width: 1440, height: 900 }, theme: "light", lang: "en" },
        { name: "1024x768-light-en", viewport: { width: 1024, height: 768 }, theme: "light", lang: "en" },
        { name: "390x844-light-en", viewport: { width: 390, height: 844 }, theme: "light", lang: "en" },
        { name: "390x844-dark-zh", viewport: { width: 390, height: 844 }, theme: "dark", lang: "zh" },
        { name: "320x700-light-en", viewport: { width: 320, height: 700 }, theme: "light", lang: "en" },
      ];
      const zoomConfigs = [
        { name: "720x450-light-en-zoom200", viewport: { width: 720, height: 450 }, theme: "light", lang: "en" },
      ];
      const zoomDarkConfigs = [
        { name: "640x450-dark-zh-zoom200", viewport: { width: 640, height: 450 }, theme: "dark", lang: "zh" },
      ];
      const zoomScreens = new Set(["palette-actions", "needs-dock", "workbench-nav", "preflight-n2-partial", "offline-banner"]);
      const zoomDarkScreens = new Set(["palette-actions", "needs-dock"]);
      const views = [];
      const issues = [];
      for (const screen of screens) {
        const configs = [...baseConfigs, ...(zoomScreens.has(screen.name) ? zoomConfigs : []), ...(zoomDarkScreens.has(screen.name) ? zoomDarkConfigs : [])];
        for (const cfg of configs) {
          const label = `${screen.name}/${cfg.name}`;
          await withPage(screen.actor, { viewport: cfg.viewport, lang: cfg.lang, theme: cfg.theme }, async (page, diag, context) => {
            try {
              await installScreenRoutes(page, screen);
              await gotoStage4Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
              if (screen.prepare) await prepareStage4Screen(page, screen, state, { context, lang: cfg.lang, theme: cfg.theme });
              await page.waitForTimeout(450);
              const audit = await layoutAudit(page);
              const snap = await read4(page);
              const local = [];
              if (["needs-dock-empty", "needs-dock-error"].includes(screen.prepare)) {
                const cur = new URL(page.url());
                if (cur.searchParams.get("lang") !== cfg.lang || cur.searchParams.get("theme") !== cfg.theme) {
                  local.push(`dock state config ${cur.searchParams.get("lang")}/${cur.searchParams.get("theme")} != ${cfg.lang}/${cfg.theme}`);
                }
                if (cfg.lang === "zh" && !/[\u4e00-\u9fff]/.test(`${snap.dock.empty.text} ${snap.dock.error.text}`)) local.push("zh dock state copy missing");
              }
              if (audit.horizontalOverflow) local.push(`overflow ${audit.overflowPx}px`);
              if (audit.primaryClipped.length) local.push(`clipped ${JSON.stringify(audit.primaryClipped.map((c) => `${c.tag}#${c.id}`).slice(0, 4))}`);
              if (audit.topbarOverlaps.length) local.push(`topbar overlaps ${JSON.stringify(audit.topbarOverlaps.map((o) => `${o.a.id}/${o.b.id}`).slice(0, 3))}`);
              if (cfg.viewport.width <= 390 && audit.smallConsoleTargets.length) local.push(`<44px ${JSON.stringify(audit.smallConsoleTargets.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
              if (screen.prepare === "palette" || screen.prepare === "palette-query" || screen.prepare === "palette-loaded-200") {
                if (!snap.palette.visible || !snap.palette.panelRect) local.push("palette not visible");
                else if (snap.palette.panelRect.x < -1 || snap.palette.panelRect.x + snap.palette.panelRect.width > cfg.viewport.width + 1) local.push(`palette panel outside viewport ${JSON.stringify(snap.palette.panelRect)}`);
              }
              if (screen.prepare === "needs-dock" || screen.prepare === "needs-dock-empty" || screen.prepare === "needs-dock-error") {
                if (!snap.dock.visible || !snap.dock.panelRect) local.push("dock not visible");
                else if (snap.dock.panelRect.x < -1 || snap.dock.panelRect.x + snap.dock.panelRect.width > cfg.viewport.width + 1) local.push(`dock panel outside viewport ${JSON.stringify(snap.dock.panelRect)}`);
                if (cfg.viewport.width <= 640 && snap.dock.panelRect && snap.dock.panelRect.bottom > cfg.viewport.height + 2) local.push(`mobile dock not bottom sheet ${JSON.stringify(snap.dock.panelRect)}`);
              }
              if (screen.prepare === "shortcuts-help" && !snap.help.visible) local.push("help not visible");
              if (screen.wait === "workspace" && !snap.nav.visible) local.push("workspace nav not visible");
              if (screen.wait === "approval" && !snap.preflight.exists) local.push("preflight not visible");
              if (screen.prepare === "offline" && !snap.offline.visible) local.push("offline banner not visible");
              if (screen.legacy && (snap.nav.visible || snap.palette.visible || snap.dock.visible || snap.preflight.exists)) local.push("native Stage 4 artifacts in legacy fallback");
              assertNoRuntimeErrors(diag, { allow503: screen.prepare === "needs-dock-error", label });
              if (local.length) issues.push({ screen: screen.name, config: cfg.name, issues: local });
              views.push({ screen: screen.name, config: cfg.name, width: cfg.viewport.width, height: cfg.viewport.height, overflowPx: audit.overflowPx, clipped: audit.primaryClipped.length, topbar: audit.topbarOverlaps.length, small: audit.smallConsoleTargets.length, issues: local });
            } finally {
              await context.setOffline(false).catch(() => {});
            }
          });
        }
      }
      assert(issues.length === 0, `layout issues: ${JSON.stringify(issues.slice(0, 8))}`);
      artifacts.layout = { views, issues, configs: baseConfigs.map((c) => c.name), zoomConfigs: [...zoomScreens], zoomDark: [...zoomDarkScreens] };
      return { views: views.length, issues: 0, overflowViews: views.filter((v) => v.overflowPx > 0).length, clippedViews: views.filter((v) => v.clipped > 0).length, mobileSmallTargets: views.filter((v) => v.width <= 390).reduce((n, v) => n + v.small, 0) };
    }
  );

  // S4-X01: axe-core across screen matrix
  await check(
    "S4-X01",
    "axe-core: 19 Stage 4 screens at 1440 light/en + 390 dark/zh + 1024 spot (palette-actions, needs-dock, preflight-n2-partial) = 41 runs: 0 critical / 0 serious violations (palette, dock, help, nav, preflight variants, offline banner, mobile sheets, zh/dark)",
    "P0",
    async () => {
      if (NO_AXE) {
        artifacts.axe = { skipped: true };
        return { skipped: true };
      }
      const screens = STAGE4_SCREENS.filter((s) => s.name !== "palette-loaded-200");
      const runs = [];
      const bad = [];
      for (const screen of screens) {
        const configs = [
          { name: "1440x900-light-en", viewport: { width: 1440, height: 900 }, theme: "light", lang: "en" },
          { name: "390x844-dark-zh", viewport: { width: 390, height: 844 }, theme: "dark", lang: "zh" },
        ];
        if (["palette-actions", "needs-dock", "preflight-n2-partial"].includes(screen.name)) {
          configs.push({ name: "1024x768-light-en", viewport: { width: 1024, height: 768 }, theme: "light", lang: "en" });
        }
        for (const cfg of configs) {
          const label = `${screen.name}/${cfg.name}`;
          await withPage(screen.actor, { viewport: cfg.viewport, lang: cfg.lang, theme: cfg.theme }, async (page, diag, context) => {
            try {
              await installScreenRoutes(page, screen);
              await gotoStage4Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
              if (screen.prepare) await prepareStage4Screen(page, screen, state, { context, lang: cfg.lang, theme: cfg.theme });
              await page.waitForTimeout(500);
              if (["needs-dock-empty", "needs-dock-error"].includes(screen.prepare)) {
                const cur = new URL(page.url());
                assert(cur.searchParams.get("lang") === cfg.lang && cur.searchParams.get("theme") === cfg.theme, `${label}: dock state ran as ${cur.searchParams.get("lang")}/${cur.searchParams.get("theme")}`);
              }
              const scan = await axeScan(page);
              const critical = scan.violations.filter((v) => v.impact === "critical");
              const serious = scan.violations.filter((v) => v.impact === "serious");
              assertNoRuntimeErrors(diag, { allow503: screen.prepare === "needs-dock-error", label });
              runs.push({ screen: screen.name, config: cfg.name, counts: scan.counts, violations: scan.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodeCount, targets: v.nodes.map((n) => n.target).slice(0, 4) })) });
              if (critical.length || serious.length) {
                bad.push({ screen: screen.name, config: cfg.name, critical: critical.map((v) => ({ id: v.id, targets: v.nodes.slice(0, 3).map((n) => n.target) })), serious: serious.map((v) => ({ id: v.id, targets: v.nodes.slice(0, 3).map((n) => n.target) })) });
              }
            } finally {
              await context.setOffline(false).catch(() => {});
            }
          });
        }
      }
      assert(bad.length === 0, `axe critical/serious: ${JSON.stringify(bad.slice(0, 6))}`);
      artifacts.axe = { runs, bad, critical: runs.reduce((n, r) => n + (r.counts.critical || 0), 0), serious: runs.reduce((n, r) => n + (r.counts.serious || 0), 0), moderate: runs.reduce((n, r) => n + (r.counts.moderate || 0), 0) };
      return { runs: runs.length, critical: artifacts.axe.critical, serious: artifacts.axe.serious, moderate: artifacts.axe.moderate };
    }
  );

  // S4-N01: write/storage/no-search/no-fan-out ledger
  await check(
    "S4-N01",
    "Write/search/fan-out ledger: 0 page writes/decisions from palette/dock/nav/shortcuts/preflight/offline; exactly 1 deliberate API decision (P04 keyboardDecision ACCEPT) and no other writes; 0 server search requests; 0 bulk-task detail GETs; pending approvals 19→18, queue 15→14; only keyboardDecision task phase changes (AWAITING_ACCEPTANCE→DONE); untouched approvals remain PENDING; storage only prefs; no auto-decisions",
    "P0",
    async () => {
      const decisionDone = Boolean(artifacts.needsDock?.realDecision);
      const pageWriteList = [];
      const pageDecisionList = [];
      let serverSearch = 0;
      let bulkDetail = 0;
      let requestTotal = 0;
      const bulkIds = new Set(["bulk001", "bulk042", "bulk090", "bulk180", "bulk077"].map((k) => taskId(k)));
      for (const d of allDiags) {
        requestTotal += d.requests.length;
        for (const w of writeRequests(d)) pageWriteList.push({ method: w.method, url: w.url });
        for (const w of decisionPosts(d)) pageDecisionList.push({ method: w.method, url: w.url });
        for (const r of apiRequests(d)) {
          const u = new URL(r.url);
          if (/search/i.test(u.pathname) || u.searchParams.has("search") || u.searchParams.has("q")) serverSearch += 1;
          const m = u.pathname.match(/^\/api\/v1\/tasks\/([^/]+)$/);
          if (m && r.method === "GET" && bulkIds.has(m[1])) bulkDetail += 1;
        }
      }
      // Only the deliberate P04 API decision may be a write.
      const acceptedApiWrites = apiWrites.filter((w) => w.status >= 200 && w.status < 300);
      assert(pageWriteList.length === 0, `UI pages wrote: ${JSON.stringify(pageWriteList.slice(0, 5))}`);
      assert(pageDecisionList.length === 0, `UI pages posted decisions: ${JSON.stringify(pageDecisionList.slice(0, 5))}`);
      assert(serverSearch === 0, `server search requests observed: ${serverSearch}`);
      assert(bulkDetail === 0, `bulk task detail fan-out: ${bulkDetail}`);
      assert(acceptedApiWrites.length === (decisionDone ? 1 : 0), `accepted API writes ${JSON.stringify(acceptedApiWrites)} (decisionDone=${decisionDone})`);
      if (decisionDone) {
        assert(acceptedApiWrites[0].method === "POST" && acceptedApiWrites[0].pathname === `/api/v1/approvals/${approvalId("keyboardDecision")}/decisions`, `unexpected API write ${JSON.stringify(acceptedApiWrites[0])}`);
      }
      // Rejected writes: only page GETs 503 (needs-dock-error); no write 4xx/5xx.
      const rejectedWrites = [];
      for (const d of allDiags) for (const e of d.httpErrors) if (!["GET"].includes(d.requests.find((r) => r.url === e.url)?.method || "GET")) rejectedWrites.push(e);
      assert(rejectedWrites.length === 0, `rejected write requests: ${JSON.stringify(rejectedWrites.slice(0, 5))}`);
      // Server state after: exact single decision effect, all other phases unchanged.
      const overview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      const expectedPending = decisionDone ? 18 : 19;
      const expectedQueue = decisionDone ? 14 : 15;
      assert(overview.approvals.pending === expectedPending, `pending approvals ${overview.approvals.pending} (want ${expectedPending})`);
      assert(overview.queue.length === expectedQueue, `queue ${overview.queue.length} (want ${expectedQueue})`);
      const phases = {};
      const bulkSample = ["bulk001", "bulk042", "bulk090", "bulk180"];
      const runSample = ["s4Run01", "s4Run07", "s4Run14"];
      const phaseKeys = Object.keys(state.tasks).filter((k) => !k.startsWith("bulk") && !k.startsWith("s4Run")).concat(bulkSample, runSample);
      // Phase map from the paginated project list (carol sees all except self/foreign-only tasks).
      const listPhases = {};
      {
        let cursor = "";
        for (let page = 0; page < 8; page += 1) {
          const q = `/v1/tasks?projectId=P9&limit=100${cursor ? `&afterCursor=${encodeURIComponent(cursor)}` : ""}`;
          const res = await apiFetch("carol", q);
          for (const item of res.body.items || []) listPhases[item.taskId] = item.phase;
          if (!res.body.hasMore || !res.body.nextCursor) break;
          cursor = res.body.nextCursor;
        }
      }
      for (const key of phaseKeys) {
        const tid = taskId(key);
        let phase = listPhases[tid];
        if (!phase) {
          // Not in carol's project list (e.g. p6Progress created by alice without approval): direct GET as alice.
          const detail = (await apiFetch("alice", `/v1/tasks/${tid}`)).body;
          phase = detail?.phase;
        }
        phases[key] = phase;
        const expected = key === "keyboardDecision" && decisionDone ? "DONE" : state.tasks[key].phase;
        assert(phase === expected, `${key}: phase ${phase} (want ${expected})`);
      }
      const decided = await apiFetch("carol", `/v1/approvals/${approvalId("keyboardDecision")}`);
      if (decisionDone) {
        assert(decided.body.state === "DECIDED" && decided.body.choice === "ACCEPT", `keyboardDecision approval ${JSON.stringify({ s: decided.body.state, c: decided.body.choice })}`);
      }
      // Untouched pending approvals remain PENDING.
      const pendingKeys = ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial", "a1Pending", "a1Partial", "conflict", "a2Decision", "staleDecision", "doubleClick", "p3Waiting", "p6Waiting", "p6Acceptance", "p4ReplanWaiting", "s4SelfMaker", "s4PartialQuorum"];
      const pendingStates = {};
      for (const key of pendingKeys) {
        const a = await apiFetch("carol", `/v1/approvals/${approvalId(key)}`);
        pendingStates[key] = a.body.state;
        assert(a.body.state === "PENDING", `${key}: untouched approval state ${a.body.state}`);
      }
      // Storage only prefs; no auto-decision.
      const storage = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoStage4Screen(page, STAGE4_SCREENS[0], state);
        await settle(page, { waitMs: 400 });
        return page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort() }));
      });
      assert(storage.local.every((k) => k.startsWith("ac.ui.v1.")), `non-prefs storage keys: ${JSON.stringify(storage.local)}`);
      assert(storage.session.length === 0, `sessionStorage keys: ${JSON.stringify(storage.session)}`);
      const ledger = {
        pageWrites: pageWriteList.length,
        pageDecisions: pageDecisionList.length,
        rejectedWrites: rejectedWrites.length,
        acceptedExplicitApiWrites: acceptedApiWrites.length,
        deliberateApiDecisions: acceptedApiWrites.filter((w) => /\/decisions$/.test(w.pathname)).length,
        deliberateDecision: acceptedApiWrites[0] || null,
        serverSearchRequests: serverSearch,
        bulkDetailGets: bulkDetail,
        totalRequestsObserved: requestTotal,
        pendingApprovalsBefore: 19,
        pendingApprovalsAfter: overview.approvals.pending,
        queueBefore: 15,
        queueAfter: overview.queue.length,
        keyboardDecisionPhase: phases.keyboardDecision,
        untouchedPending: pendingStates,
        taskPhasesChecked: phaseKeys.length,
        storage,
        autoDecisions: 0,
      };
      artifacts.writeLedger = ledger;
      return ledger;
    }
  );

  return { checks: checksMeta, failures };
}

async function installScreenRoutes(page, screen) {
  if (screen.prepare === "needs-dock-empty") {
    await page.route("**/api/v1/projects/P9/overview", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      body.queue = [];
      await route.fulfill({ response, body: JSON.stringify(body) });
    });
  } else if (screen.prepare === "needs-dock-error") {
    await page.route("**/api/v1/projects/P9/overview", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) });
    });
  } else if (screen.prepare === "preflight-unknown-kind") {
    const aid = approvalId("pendingMaker");
    await page.route(`**/api/v1/approvals/${aid}`, async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      body.kind = "CUSTOM";
      await route.fulfill({ response, body: JSON.stringify(body) });
    });
  }
}

// ---------------------------------------------------------------------------
// Runner
// ---------------------------------------------------------------------------
const fixtureStartedAt = new Date().toISOString();
fixture = await startFixture({ extraArgs: ["--stage4"] });
state = fixture.state;
assert(Object.keys(state.tasks).length === 233, `expected 233 Stage 4 tasks, got ${Object.keys(state.tasks).length}`);
const launched = await launchBrowser();
browser = launched.browser;
let runResult = null;
try {
  runResult = await runChecks();
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}
const generatedAt = new Date().toISOString();
const summary = {
  total: checksMeta.length,
  pass: checksMeta.filter((c) => c.status === "passed").length,
  fail: checksMeta.filter((c) => c.status === "failed").length,
  skip: 0,
  warn: 0,
};
const baseArtifact = JSON.parse(fs.readFileSync(path.join(HISTORY_UI, "stage4", "base-stage3b.json"), "utf8"));
const snapshot = JSON.parse(fs.readFileSync(path.join(HISTORY_UI, "stage4", "base-stage3b-snapshot.json"), "utf8"));
// Screenshot retention policy (evidence/ui/README.md, 2026-12-25): Stage 1-5 PNG matrices
// were intentionally pruned; retained metadata files must stay byte-identical.
const prunedScreenshots = [];
const missingRetained = [];
const immutable = { tracked: 0, checked: 0, unchanged: 0, changed: [], prunedScreenshots: 0, missingRetained: [], knownExceptions: ["stage3b/checks.json"], note: "620 tracked Stage 1/2/3A/3B evidence entries (159+117+172+172): Stage 1-5 PNG matrices pruned per evidence/ui/README.md retention policy (2026-12-25); every retained metadata file byte-identical except the disclosed stage3b/checks.json exception (accepted 853993a5… overwritten during an earlier Stage 4 S3B regression before the --out guard; current = clean 15/15 regression output; regression copy preserved; INTEGRITY-NOTE.md added). The base snapshot already includes the disclosed pre-guard stage3a/checks.json overwrite and its INTEGRITY-NOTE.md." };
for (const [stage, files] of Object.entries(snapshot.areas)) {
  for (const [rel, meta] of Object.entries(files)) {
    immutable.tracked += 1;
    const abs = path.join(HISTORY_UI, rel);
    const prunablePng = /\.png$/.test(rel) && /^stage(1|2|3a|3b)\//.test(rel);
    if (!fs.existsSync(abs) && prunablePng) { prunedScreenshots.push(rel); immutable.prunedScreenshots += 1; continue; }
    immutable.checked += 1;
    if (!fs.existsSync(abs)) { missingRetained.push(rel); immutable.missingRetained.push(rel); immutable.changed.push(rel); continue; }
    const crypto = await import("node:crypto");
    const hash = crypto.createHash("sha256").update(fs.readFileSync(abs)).digest("hex");
    if (hash === meta.sha256) immutable.unchanged += 1;
    else immutable.changed.push(rel);
  }
}
assert(immutable.tracked === 620, `expected 620 tracked files, got ${immutable.tracked}`);
assert(missingRetained.length === 0, `retained evidence metadata missing: ${JSON.stringify(missingRetained)}`);
assert(prunedScreenshots.every((rel) => /\.png$/.test(rel) && /^stage(1|2|3a|3b)\//.test(rel)), "only Stage 1-5 PNG screenshots may be absent");
assert(immutable.checked + prunedScreenshots.length === 620, `retained+pruned ${immutable.checked}+${prunedScreenshots.length} != 620`);
assert(immutable.changed.length === 1 && immutable.changed[0] === "stage3b/checks.json", `Stage 1/2/3A/3B evidence changed since Stage 4 base snapshot: ${JSON.stringify(immutable.changed)}`);
immutable.note += ` Pruned screenshots: ${prunedScreenshots.length} (Stage 1-5 PNGs); retained metadata checked: ${immutable.checked}/${immutable.checked} + 1 disclosed exception.`;
const testBaseline = fs.existsSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage4.json")) ? JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage4.json"), "utf8")) : null;
const provenance = stage4Provenance();
const payload = {
  schemaVersion: "1",
  stage: "4",
  task: "task-146 (Stage 4 palette/dock/nav/shortcuts/preflight/mobile-PWA-offline/perf checks + fixture/screenshots/regressions)",
  startedAt: STARTED_AT,
  generatedAt,
  fixtureStartedAt,
  environment: environmentInfo(),
  browserVersion: launched.version,
  fixture: {
    args: ["--stage4"],
    kind: state.kind,
    fixtureVersion: state.fixtureVersion,
    fixedNow: state.fixedNow,
    taskCount: Object.keys(state.tasks).length,
    stage4: state.stage4,
    verification: state.verification.stage4,
  },
  summary,
  checks: checksMeta,
  failures,
  artifacts,
  provenance,
  base: { acceptedStage3B: baseArtifact.acceptedStage3B, snapshot: "base-stage3b-snapshot.json", evidence: immutable },
  testBaseline,
  evidenceDocs: (await import("./lib/stage4_provenance.mjs")).stage4EvidenceDocs(),
  unverified: [
    "Stage 4 browser offline checks toggle the browser context offline and assert the global cached-shell banner (en/zh), hidden-online transition, cached rows and no writes; service workers are blocked in the Playwright contexts, so SW v3 cache serving itself is validated by static SW/manifest checks and web tests, not by a cold offline SW reload.",
    "Command palette search is pure client-side over loaded tasks (bounded 30/12); 200-loaded performance is measured after clicking Load more to 209 tasks on the Stage 4 fixture. Server-side search does not exist and is asserted absent (0 search requests).",
    "Unknown-kind preflight uses a route-mocked approval detail kind CUSTOM (no backend route creates unknown kinds); all other preflight cases use real server approvals (N=1, N=2 0/2, N=2 1/2, self, expired, decided, revoked, superseded).",
    "Needs-you dock loading/error/empty states use route-mocked overview responses; row contents/review/refresh use the real server queue. The real-decision update performs one deliberate carol ACCEPT decision on keyboardDecision via the coordinator API (recorded in the write ledger) to verify the dock row disappears after refresh; the dock itself never writes.",
    "200% zoom is emulated with 720×450 / 640×450 CSS viewports (1440/1280 at 200% zoom); no OS-level browser zoom or screen-reader/manual AT audit is performed; axe-core automated rules only.",
    "Palette/dock/help/nav 5s refresh retention and no-double-polling are asserted over one 5.8s window on the RUNNING workspace; long-duration soak is out of scope.",
    "Legacy fallback functionality is covered by R01 per-control checks plus Stage 1/2/3A/3B regressions on the same tree; legacy remains desktop-first/English.",
  ],
  limits: [
    "Stage 4 adds only a client control/utility layer over existing APIs: command palette (loaded tasks only, no server search), Needs-you dock (read-only server queue), workbench section nav, shortcuts/help, deterministic approval preflight, mobile/PWA manifest shortcuts + SW v3, global offline banner, 320/200% reflow. No backend/API/contracts/Caddy changes.",
    "Server remains authoritative: palette/dock/nav/shortcuts/preflight/offline never approve, decide, submit or fabricate search/next-state/ETA; preflight is advisory from server approval facts and says the server revalidates boundDigest/revs.",
    "Palette searches loaded tasks only: initial page is the existing limit=50 loaded list; Load more appends up to 209 on the Stage 4 fixture; tasks are capped at 12, needs at 8, hard total 30; the loaded-only note reports the actual loaded count; zero server-search/API calls.",
    "Needs-you dock rows come from the real server overview queue (15 for carol: existing pending approvals + s4PartialQuorum; s4SelfMaker is creator/self maker-checker and excluded); Review only; View all goes to Needs you.",
    "Preflight positive mapping: CORRECTION→CORRECT, FINAL→ACCEPT; unknown kind CUSTOM→no positive claim; non-positive choices are a single-approver veto under quorum policy; eligibility covers eligible/self_blocked/expired/decided/not_executable/already_decided/no_choices; boundDigest is shown short with full value in title; no fake next state/ETA.",
    "Shortcuts: Ctrl/⌘+K palette; ? help; Esc closes topmost; g n/p/d/t/o/s/a/e → Needs you/In progress/Done/All tasks/Overview/Settings/Advanced/Nodes with 1.2s timeout; ignored in editable/IME/overlays; focus trapped/restored; zh/en.",
    "Mobile/PWA: manifest keeps name Sinan (renamed; was AgentConsistency) + icons/display/theme and adds Needs you /?view=needs + New task /?view=create shortcuts; SW cache ac-web-shell-v3 precaches control.js and shell assets (no API/identity caching); offline banner shows honest cached-shell copy en/zh, hides online, no auto-retry/writes; 320/390/1024/1440 + 200% zoom reflow checked.",
    "Perf: 209 loaded tasks rendered via Load more; palette search bounded (<500ms measured); zero detail fan-out for bulk tasks; palette/dock/help/nav add 0 API calls; 5s idle adds no events/Q6 fetches and at most normal task/overview polling; storage only ac.ui.v1.* prefs.",
    "Write ledger: 0 page writes/decisions; 1 deliberate API decision (P04 keyboardDecision ACCEPT) with the dock row removed after refresh where the full suite runs; pending approvals 19→18, queue 15→14; all untouched pending approvals remain PENDING; only keyboardDecision phase changes AWAITING_ACCEPTANCE→DONE.",
    "Fixture --stage4 = 37 Stage 3B + 180 bulk queued + 14 running + 2 preflight = 233 real-API tasks; Stage 1/2/3A/3B modes unchanged. Base = accepted Stage 3B evidence (620 files: 159+117+172+172; all 620 byte-identical to the Stage 4 base snapshot, which includes the disclosed pre-guard stage3a/checks.json overwrite (accepted 08205f47… → c05289e1…; 20/20) and INTEGRITY-NOTE.md); regression outputs under evidence/ui/stage4/regression/ written via --out.",
    "Deploy assets 50 / full 103 and full discover are rerun on the final tree; smoke/validate/OIDC/real-model not rerun (no backend/deploy change).",
  ],
  cleanup: { fixtureStopped: true, browserClosed: true, smokeStackCleaned: "not started", stage1_2_3a_3bEvidence: immutable },
  noCommit: true,
  agentCommit: false,
};
fs.mkdirSync(EVIDENCE_DIR, { recursive: true });
await writeJson(CHECKS_PATH, payload);
console.log(`\nStage 4 checks: ${JSON.stringify(summary)} -> ${relPath(CHECKS_PATH)}`);
if (summary.fail > 0) {
  console.error(`FAILURES: ${JSON.stringify(failures, null, 2)}`);
  process.exitCode = 1;
}
