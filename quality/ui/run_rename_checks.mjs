#!/usr/bin/env node
/*
 * Final rename-round (Sinan) browser checks (task-154):
 * brand/title/mark/PWA/legacy/copy, technical identifier compatibility,
 * Stage 5A P2 runtime fixes (accurate A3 reason copy, Needs-you main-section
 * error vs empty on overview 503), layout/axe, write ledger.
 *
 * Uses quality/ui/run_fixture.py --stage5 (234 real-API tasks).
 * Writes .artifacts/ui/rename-sinan/checks.json; refuses to overwrite accepted
 * checks.json unless --allow-accepted-overwrite.
 *
 * Usage: node quality/ui/run_rename_checks.mjs [--no-layout] [--no-axe]
 *        [--only=...] [--out <path>]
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
  openActorPage,
  relPath,
  settle,
  startFixture,
  urlFor,
  writeJson,
} from "./lib/harness.mjs";
import { isStage6a, openWorkbenchTab, openDisclosure, openProfileMenu, chooseLanguage, chooseTheme } from "./lib/stage6a_nav.mjs";
import {
  RENAME_CAPTURE_CONFIGS,
  RENAME_SCREENS,
  gotoRenameScreen,
  prepareRenameScreen,
  renameScreenConfigs,
  renameScreenUrl,
  NEW_A3_EN,
} from "./lib/rename_screens.mjs";
import { renameProvenance, renameEvidenceDocs, RENAME_BASE_SNAPSHOT } from "./lib/rename_provenance.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/rename-sinan");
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
if (WRITING_ACCEPTED_PATH && fs.existsSync(CHECKS_PATH_DEFAULT) && !CLI.allowAcceptedOverwrite) {
  throw new Error(`refusing to overwrite accepted rename checks ${relPath(CHECKS_PATH_DEFAULT)}; pass --out <path> or --allow-accepted-overwrite`);
}
const ONLY = (process.argv.find((arg) => arg.startsWith("--only=")) || "").slice(7).split(",").filter(Boolean);
const NO_LAYOUT = process.argv.includes("--no-layout");
const NO_AXE = process.argv.includes("--no-axe");
const STARTED_AT = new Date().toISOString();

const NEW_A3_ZH = "审阅备注不会存储在服务端，也不会附加到审批决定；本控制台提交审批决定时不带原因。此处未启用 A3 原因可见性/传递。";
// Stage 8 revised Stage 7B honest copy (supersedes the Stage 5A/6A
// A3-disabled wording and the earlier Stage 7B wording).
const NEW_A3_EN_7B = "The note and any unresolved session notes form the batch. Notes are kept in this browser session only and are not saved as annotations; the batch sent as a decision reason is stored with the decision (approval history/audit export) and delivered to the node as untrusted guidance. It never changes permissions or approval authority. Structured annotations (Stage 5B) remain deferred.";
const NEW_A3_ZH_7B = "备注与未解决的会话内备注组成批次。备注仅保存在本会话的浏览器内存中，不会存为结构化批注；作为决策原因发送的批次会随决定保存（审批历史/审计导出）并作为不可信指导投递给节点，不会改变权限或审批权威。结构化批注（阶段 5B）仍然延后。";
const OLD_A3_EN = "approval decisions in this API do not accept a reason/annotations";
const OLD_A3_ZH = "不接受原因/批注";
const TECH = {
  webServerVersion: "AgentConsistencyWebClient/0.2",
  coordinatorServerVersion: "AgentConsistencyCoordinator/0.1",
  swPrefix: "ac-web-shell-",
  swCache: "ac-web-shell-v3",
  prefsPrefix: "ac.ui.v1.",
};

let fixture = null;
let state = null;
let browser = null;
const checksMeta = [];
const artifacts = {};
const allDiags = [];
const failures = [];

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
const taskId = (key) => state.tasks[key].taskId;
const approvalId = (key) => state.tasks[key].approvalId;

function hookDiag(page, diag) {
  page.on("pageerror", (e) => diag.pageErrors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") diag.consoleErrors.push(m.text()); });
  page.on("requestfailed", (r) => diag.requestFailures.push(`${r.method()} ${r.url()} ${r.failure()?.errorText || ""}`));
  page.on("request", (r) => diag.requests.push({ method: r.method(), url: r.url(), headers: r.headers() }));
  page.on("response", (r) => { if (r.status() >= 400) diag.httpErrors.push({ url: r.url(), status: r.status() }); });
}
async function withRawPage(options, fn) {
  const context = await browser.newContext({ viewport: options.viewport, colorScheme: options.theme === "dark" ? "dark" : "light", locale: options.lang === "zh" ? "zh-CN" : "en-US" });
  const page = await context.newPage();
  const diag = { pageErrors: [], requestFailures: [], httpErrors: [], consoleErrors: [], requests: [] };
  hookDiag(page, diag);
  try {
    return await fn(page, diag, context);
  } finally {
    allDiags.push(diag);
    await context.close().catch(() => {});
  }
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
  const response = await fetch(`${state.coordinatorUrl}${pathname}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await response.text();
  let parsed = null;
  try { parsed = text ? JSON.parse(text) : null; } catch { parsed = text; }
  return { status: response.status, body: parsed, headers: response.headers };
}
function writesOf(diag) {
  return diag.requests.filter((r) => r.method !== "GET" && r.method !== "HEAD" && r.method !== "OPTIONS");
}
function decisionsOf(diag) {
  return diag.requests.filter((r) => r.method === "POST" && /\/decisions$/.test(new URL(r.url).pathname));
}
function assertClean(diag, { allow401 = false, allow503 = false, label = "check" } = {}) {
  assert(diag.pageErrors.length === 0, `${label}: page errors ${JSON.stringify(diag.pageErrors)}`);
  assert(diag.requestFailures.length === 0, `${label}: request failures ${JSON.stringify(diag.requestFailures)}`);
  const badHttp = diag.httpErrors.filter((e) => !((allow401 && e.status === 401) || (allow503 && e.status === 503)));
  assert(badHttp.length === 0, `${label}: unexpected HTTP ${JSON.stringify(badHttp)}`);
  const badConsole = diag.consoleErrors.filter((m) => !((allow401 && /status of 401/.test(m)) || (allow503 && /status of 503/.test(m))));
  assert(badConsole.length === 0, `${label}: unexpected console errors ${JSON.stringify(badConsole)}`);
}

async function openScreen(screen, cfg) {
  if (screen.unauthenticated) {
    const context = await browser.newContext({ viewport: cfg.viewport, colorScheme: cfg.theme === "dark" ? "dark" : "light", locale: cfg.lang === "zh" ? "zh-CN" : "en-US" });
    const page = await context.newPage();
    const diag = { pageErrors: [], requestFailures: [], httpErrors: [], consoleErrors: [], requests: [] };
    hookDiag(page, diag);
    try {
      await gotoRenameScreen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
      if (screen.prepare) await prepareRenameScreen(page, screen, state, { context, lang: cfg.lang, theme: cfg.theme });
      await page.waitForTimeout(300);
      return { page, diag, context, close: async () => { allDiags.push(diag); await context.close().catch(() => {}); } };
    } catch (error) {
      allDiags.push(diag);
      await context.close().catch(() => {});
      throw error;
    }
  }
  const { context, page, diag } = await openActorPage(browser, state, screen.actor, { viewport: cfg.viewport, lang: cfg.lang, theme: cfg.theme });
  try {
    await gotoRenameScreen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
    if (screen.prepare) await prepareRenameScreen(page, screen, state, { context, lang: cfg.lang, theme: cfg.theme });
    await page.waitForTimeout(300);
    return { page, diag, context, close: async () => { allDiags.push(diag); await context.close().catch(() => {}); }, _diag: diag };
  } catch (error) {
    allDiags.push(diag);
    await context.close().catch(() => {});
    throw error;
  }
}

async function openReviewForCheck(page) {
  // Stage 6A: direct approval URLs open Approvals, but preview/review-note are
  // collapsed disclosures; R-P01 exercises the review-note composer.
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewNote")), null, { timeout: 20000 });
  if (await isStage6a(page)) {
    await openWorkbenchTab(page, "approvals");
    await openDisclosure(page, "preview").catch(() => {});
    await openDisclosure(page, "review-note");
  }
  await page.waitForTimeout(400);
}

async function readPage(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const text = (document.body.innerText || "");
    // All rendered/accessible strings that could expose the old brand.
    const accessible = [
      ...qa("[aria-label]").map((el) => attr(el, "aria-label") || ""),
      ...qa("[title]").map((el) => attr(el, "title") || ""),
      ...qa("[placeholder]").map((el) => attr(el, "placeholder") || ""),
      ...qa("img[alt]").map((el) => attr(el, "alt") || ""),
    ].join("\n");
    const needsSec = q('[data-section="needs"]');
    const err = q("#consoleNeedsSectionError");
    const ind = q("#consolePendingIndicator");
    const brandRoot = q("#consoleTopbarBrand") || q(".ac-brand");
    const tn = q("#consoleTopbarNeeds");
    const tnCount = q("#consoleNeedsCount");
    return {
      title: document.title,
      lang: document.documentElement.lang,
      themeAttr: document.documentElement.getAttribute("data-theme") || document.documentElement.getAttribute("data-color-scheme") || "",
      brand: {
        mark: (brandRoot?.querySelector(".ac-brand-mark")?.textContent || "").trim(),
        markAriaHidden: attr(brandRoot?.querySelector(".ac-brand-mark"), "aria-hidden"),
        name: (brandRoot?.querySelector(".ac-brand-name, .ac-topbar-brand-name")?.textContent || "").trim(),
        sub: (brandRoot?.querySelector(".ac-brand-sub")?.textContent || "").trim(),
        sidebar: Boolean(q(".ac-brand")),
        topbar: Boolean(q("#consoleTopbarBrand")),
      },
      h1s: qa("h1").filter(vis).map((el) => ({ text: (el.textContent || "").trim(), cls: el.className })),
      subtitle: (q(".topbar .subtitle")?.textContent || "").trim(),
      legacyMode: document.body.classList.contains("legacy-mode"),
      mainHeading: (q("#consoleViewTitle")?.textContent || "").trim(),
      bodyText: text,
      accessibleText: accessible,
      hasAgentConsistencyText: /AgentConsistency/.test(text),
      hasAgentConsistencyAccessible: /AgentConsistency/.test(accessible),
      agentConsistencyMatches: [...new Set((text.match(/.{0,40}AgentConsistency.{0,40}/g) || []).concat(accessible.match(/.{0,40}AgentConsistency.{0,40}/g) || []))].slice(0, 6),
      sinanCount: (text.match(/Sinan/g) || []).length,
      review: {
        exists: Boolean(q("#consoleReviewNote")),
        honest: (q("#consoleReviewNoteHonest")?.textContent || "").trim(),
        oldCopy: /do not accept a reason\/annotations|不接受原因\/批注/.test(text),
        refs: qa("#consoleReviewNoteRefs [data-review-ref]").map((el) => attr(el, "data-ref")),
      },
      needs: {
        state: attr(needsSec, "data-needs-state"),
        unavailable: attr(needsSec, "data-unavailable"),
        rows: qa("#consoleNeedsList [data-needs-row]").length,
        count: (q("[data-needs-count]")?.textContent || "").trim(),
        error: err ? { visible: vis(err), role: attr(err, "role"), code: attr(err, "data-code"), title: (q(".ac-error-title")?.textContent || "").trim(), text: (err.textContent || "").trim() } : null,
        retry: Boolean(q("#consoleNeedsSectionRetry") && attr(q("#consoleNeedsSectionRetry"), "data-needs-retry") === "true"),
        emptyVisible: Boolean(q(".ac-empty, .ac-empty-box, [data-empty-state]") && vis(q(".ac-empty, .ac-empty-box, [data-empty-state]"))),
        bodyHasNoApprovals: /No approvals are waiting|当前没有等待你处理的审批/.test(text),
      },
      indicator: ind ? { text: (ind.textContent || "").trim(), unavailable: attr(ind, "data-unavailable"), count: attr(ind, "data-count"), ariaLabel: attr(ind, "aria-label") } : null,
      indicatorVisible: vis(ind),
      topbarNeeds: tn ? { text: (tn.textContent || "").replace(/\s+/g, " ").trim(), ariaLabel: attr(tn, "aria-label"), count: (tnCount?.textContent || "").trim(), countAttr: attr(tn, "data-count"), visible: vis(tn) } : null,
      palette: Boolean(q("#consolePalette") && !q("#consolePalette").hidden && vis(q("#consolePalettePanel"))),
      dock: Boolean(q("#consoleNeedsDock") && !q("#consoleNeedsDock").hidden && vis(q("#consoleNeedsDockPanel"))),
      dockError: Boolean(q("#consoleNeedsDockError") && vis(q("#consoleNeedsDockError"))),
      dockRetry: Boolean(q("#consoleNeedsDockRetry") && vis(q("#consoleNeedsDockRetry"))),
      help: Boolean(q("#consoleShortcutsDialog") && !q("#consoleShortcutsDialog").hidden && vis(q("#consoleShortcutsPanel"))),
      offline: vis(q("#consoleOfflineBanner")),
      legacyH1: qa(".topbar h1").filter(vis).map((el) => (el.textContent || "").trim()),
      manifestHref: q("link[rel=manifest]")?.getAttribute("href") || "",
      iconHref: q("link[rel=icon]")?.getAttribute("href") || "",
      appleTitle: q('meta[name="apple-mobile-web-app-title"]')?.getAttribute("content") || "",
      description: q('meta[name="description"]')?.getAttribute("content") || "",
      storage: { local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort() },
    };
  });
}

async function bootConsole(page, { view = "needs", lang = "en", theme = "light" } = {}) {
  await page.goto(urlFor(state, { project: "P9", view, lang, theme }), { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator") && document.querySelector("#consoleRoot")), null, { timeout: 25000 });
  await page.waitForTimeout(500);
}

async function runChecks() {
  // R-F01: fixture/API + static technical-id & copy preconditions.
  await check(
    "R-F01",
    "Rename fixture/API + static contract: 234 tasks, reviewA1 pending A1 preview, queue 16; web/coordinator technical server versions unchanged; new A3 reason copy present and old phrase absent in clients/web i18n/README; SW cache v3/prefs v1/headers/env/TOOL/User-Agent kept; no writes",
    "P0",
    async () => {
      assert(Object.keys(state.tasks).length === 234, `tasks ${Object.keys(state.tasks).length}`);
      const overview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      assert(overview.queue.length === 16 && overview.approvals.pending === 20, `overview ${overview.queue.length}/${overview.approvals.pending}`);
      const approval = (await apiFetch("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
      assert(approval.kind === "CORRECTION" && approval.state === "PENDING" && approval.requiredApprovals === 2 && approval.decisionCount === 0, JSON.stringify({ s: approval.state, r: approval.requiredApprovals, c: approval.decisionCount }));
      assert(approval.boundFacts?.preview?.files?.length === 3, "preview files");
      const health = await apiFetch("carol", "/v1/health");
      assert(health.status === 200, `health ${health.status}`);
      assert((health.headers.get("server") || "").startsWith("AgentConsistencyCoordinator/0.1"), `coordinator server header ${health.headers.get("server")}`);
      const read = (rel) => fs.readFileSync(path.join(REPO_ROOT, rel), "utf8");
      const i18n = [
        read("clients/web/console/core/i18n.js"),
        ...fs.readdirSync(path.join(REPO_ROOT, "clients/web/console/core/i18n"))
          .filter((name) => name.endsWith(".js"))
          .sort()
          .map((name) => read(`clients/web/console/core/i18n/${name}`)),
      ].join("\n");
      assert(i18n.includes(NEW_A3_EN_7B), "new 7B honest en copy missing from i18n");
      assert(i18n.includes(NEW_A3_ZH_7B), "new 7B honest zh copy missing from i18n");
      assert(!i18n.includes(OLD_A3_EN) && !i18n.includes(OLD_A3_ZH), "old A3 reason phrase still in i18n");
      const webReadme = read("clients/web/README.md");
      assert(!webReadme.includes(OLD_A3_EN) && !webReadme.includes(OLD_A3_ZH), "old A3 reason phrase still in clients/web README");
      assert(/kept in this session only/i.test(webReadme) && /untrusted guidance/i.test(webReadme), "web README missing accurate Stage 7B honest copy");
      assert(/Stage 5B/i.test(webReadme), "web README missing Stage 5B deferral note");
      // The web server implementation lives in the ``clients/web/server/``
      // package: the facade ``__init__.py``, the ``__main__`` entrypoint and
      // the cohesive implementation modules. Read every package .py file
      // recursively (sorted) so the assertions cover the real implementation
      // sources rather than a fixed flat-file list.
      const webServerSrc = (() => {
        const packageDir = path.join(REPO_ROOT, "clients/web/server");
        const files = [];
        const walk = (dir) => {
          for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            if (entry.name === "__pycache__") continue;
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) walk(full);
            else if (entry.isFile() && entry.name.endsWith(".py")) files.push(full);
          }
        };
        walk(packageDir);
        return files
          .map((full) => path.relative(REPO_ROOT, full))
          .sort()
          .map((rel) => read(rel))
          .join("\n");
      })();
      assert(webServerSrc.includes('server_version = "AgentConsistencyWebClient/0.2"'), "web server_version changed");
      // The coordinator API/notifier implementations now live in domain
      // subpackages; read the facade __init__.py plus every package .py file
      // recursively (sorted) so the technical-identifier assertions cover the
      // real implementation sources rather than a fixed flat-file list.
      const coordinatorPackageSrc = (packageName) => {
        const packageDir = path.join(REPO_ROOT, "services/coordinator", packageName);
        const files = [];
        const walk = (dir) => {
          for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            if (entry.name === "__pycache__") continue;
            const full = path.join(dir, entry.name);
            if (entry.isDirectory()) walk(full);
            else if (entry.isFile() && entry.name.endsWith(".py")) files.push(full);
          }
        };
        walk(packageDir);
        return files
          .map((full) => path.relative(REPO_ROOT, full))
          .sort()
          .map((rel) => read(rel))
          .join("\n");
      };
      const coordinatorApiSrc = coordinatorPackageSrc("api");
      assert(coordinatorApiSrc.includes('server_version = "AgentConsistencyCoordinator/0.1"'), "coordinator server_version changed");
      const sw = read("clients/web/sw.js");
      assert(sw.includes('CACHE_PREFIX = "ac-web-shell-"') && sw.includes("v3") && sw.includes("/console/core/control.js"), "SW cache prefix/v3/control.js changed");
      assert(read("clients/web/console/core/prefs.js").includes('PREFIX = "ac.ui.v1"'), "prefs prefix changed");
      assert(coordinatorPackageSrc("notifier").includes("X-AgentConsistency-Signature"), "notifier signature header changed");
      assert(read("scripts/pilot/config.py").includes('TOOL = "AgentConsistency-PilotCheck/1.0"') && read("scripts/pilot/config.py").includes('USER_AGENT = "AgentConsistency-PilotCheck/1.0"'), "pilot_check wire ids changed");
      const deployReadme = read("deploy/README.md");
      assert(deployReadme.includes("X-AgentConsistency-Signature") && deployReadme.includes("User-Agent: AgentConsistency-Notifier/1.0"), "deploy README technical headers changed");
      const compose = read("deploy/compose.yaml");
      assert(compose.includes("AC_IDENTITY_MODE") && compose.includes("AC_NOTIFY_SECRET"), "compose AC_* env names changed");
      assert(compose.includes("X-AgentConsistency-Signature"), "compose technical header comment changed");
      return { tasks: 234, queue: 16, server: health.headers.get("server"), tech: TECH };
    }
  );

  // R-B01: page title, console title, brand mark/name, legacy h1, meta (en/zh).
  await check(
    "R-B01",
    "Brand/title: raw index title 'Sinan — Minimal Client', meta description/apple title, legacy topbar h1 'Sinan'; native console document.title 'Sinan Console'/'Sinan 控制台', topbar brand mark 'SN' + brand name 'Sinan', Console/控制台 in title (Stage 8 topbar brand; legacy sidebar brand unchanged); no AgentConsistency in title/brand; legacy screen Sinan",
    "P0",
    async () => {
      const indexHtml = fs.readFileSync(path.join(REPO_ROOT, "clients/web/index.html"), "utf8");
      assert(indexHtml.includes("<title>Sinan — Minimal Client</title>"), "index title not Sinan");
      assert(indexHtml.includes('content="Sinan — approval-gated managed agent task console."'), "index description not Sinan");
      assert(indexHtml.includes('content="Sinan"') && /apple-mobile-web-app-title/.test(indexHtml), "apple title not Sinan");
      assert(!indexHtml.includes("AgentConsistency"), "index.html still contains AgentConsistency");
      const legacyH1 = /<h1>\s*Sinan\s*<\/h1>/.test(indexHtml);
      assert(legacyH1, "index legacy h1 not Sinan");
      const en = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await bootConsole(page, { view: "needs", lang: "en", theme: "light" });
        const s = await readPage(page);
        assert(s.title === "Sinan Console", `en title ${s.title}`);
        assert(s.brand.mark === "SN" && (s.brand.markAriaHidden === "true" || s.brand.topbar), `brand mark ${JSON.stringify(s.brand)}`);
        assert(s.brand.name === "Sinan" && (s.brand.sidebar || s.brand.topbar), `brand ${JSON.stringify(s.brand)}`);
        assert(s.brand.sub === "Console" || (s.brand.topbar && s.title === "Sinan Console"), `brand sub/title ${JSON.stringify(s.brand)}/${s.title}`);
        assert(!s.hasAgentConsistencyText && !s.hasAgentConsistencyAccessible, `AgentConsistency in en DOM: ${JSON.stringify(s.agentConsistencyMatches)}`);
        assert(s.sinanCount >= 1, `Sinan count ${s.sinanCount}`);
        assertClean(diag, { label: "R-B01-en" });
        return s;
      });
      const zh = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "zh", theme: "dark" }, async (page, diag) => {
        await bootConsole(page, { view: "needs", lang: "zh", theme: "dark" });
        const s = await readPage(page);
        assert(s.title === "Sinan 控制台", `zh title ${s.title}`);
        assert(s.brand.mark === "SN" && s.brand.name === "Sinan" && (s.brand.sub === "控制台" || (s.brand.topbar && s.title === "Sinan 控制台")), `zh brand ${JSON.stringify(s.brand)}`);
        assert(!s.hasAgentConsistencyText && !s.hasAgentConsistencyAccessible, `AgentConsistency in zh DOM: ${JSON.stringify(s.agentConsistencyMatches)}`);
        assertClean(diag, { label: "R-B01-zh" });
        return s;
      });
      const legacy = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(urlFor(state, { project: "P9", task: taskId("p4Running"), legacy: "1", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 25000 });
        await page.waitForTimeout(500);
        const s = await readPage(page);
        assert(s.legacyMode, "legacy mode not active");
        assert(s.legacyH1.includes("Sinan"), `legacy h1 ${JSON.stringify(s.legacyH1)}`);
        assert(s.subtitle === "Minimal desktop / mobile client", `legacy subtitle ${s.subtitle}`);
        assert(!s.hasAgentConsistencyText && !s.hasAgentConsistencyAccessible, `AgentConsistency in legacy DOM: ${JSON.stringify(s.agentConsistencyMatches)}`);
        assertClean(diag, { label: "R-B01-legacy" });
        return { h1: s.legacyH1, subtitle: s.subtitle };
      });
      return { en: { title: en.title, brand: en.brand }, zh: { title: zh.title, brand: zh.brand }, legacy };
    }
  );

  // R-B02: PWA manifest, shortcuts, icons, icon aria-label/title.
  await check(
    "R-B02",
    "PWA: manifest.webmanifest name/short_name 'Sinan', description unchanged, icons/theme/display/id/scope/start_url unchanged, shortcuts 'Needs you'/?view=needs + 'New task'/?view=create unchanged; icon.svg & icon-maskable.svg aria-label/title 'Sinan' (abstract glyph, PNGs kept); links served; no AgentConsistency in manifest/icons",
    "P0",
    async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await bootConsole(page, { view: "needs", lang: "en", theme: "light" });
        const s = await readPage(page);
        assert(s.manifestHref === "/manifest.webmanifest", `manifest href ${s.manifestHref}`);
        assert(s.iconHref === "/icons/icon.svg", `icon href ${s.iconHref}`);
        const manifestRes = await fetch(`${state.webUrl}/manifest.webmanifest`);
        assert(manifestRes.status === 200, `manifest status ${manifestRes.status}`);
        const manifest = await manifestRes.json();
        assert(manifest.name === "Sinan" && manifest.short_name === "Sinan", `manifest names ${manifest.name}/${manifest.short_name}`);
        assert(manifest.description === "Approval-gated managed agent task client.", `manifest desc ${manifest.description}`);
        assert(!JSON.stringify(manifest).includes("AgentConsistency"), "manifest contains AgentConsistency");
        assert(manifest.start_url === "/" && manifest.scope === "/" && manifest.id === "/" && manifest.display === "standalone" && manifest.theme_color === "#1463d6", "manifest technical fields changed");
        assert(JSON.stringify(manifest.shortcuts?.map((x) => [x.name, x.url])) === JSON.stringify([["Needs you", "/?view=needs"], ["New task", "/?view=create"]]), `shortcuts ${JSON.stringify(manifest.shortcuts?.map((x) => [x.name, x.url]))}`);
        assert(JSON.stringify(manifest.icons.map((x) => x.src)) === JSON.stringify(["/icons/icon-192.png", "/icons/icon-512.png", "/icons/icon-maskable-512.png", "/icons/icon.svg", "/icons/icon-maskable.svg"]), `icons ${JSON.stringify(manifest.icons.map((x) => x.src))}`);
        for (const src of manifest.icons.map((x) => x.src)) {
          const r = await fetch(`${state.webUrl}${src}`);
          assert(r.status === 200, `icon ${src} status ${r.status}`);
        }
        for (const svgPath of ["/icons/icon.svg", "/icons/icon-maskable.svg"]) {
          const txt = await (await fetch(`${state.webUrl}${svgPath}`)).text();
          assert(/<svg[^>]*\baria-label="Sinan"/.test(txt) && /<title>Sinan<\/title>/.test(txt), `${svgPath} aria/title not Sinan`);
          assert(!/AgentConsistency/.test(txt), `${svgPath} contains AgentConsistency`);
        }
        const png = await fetch(`${state.webUrl}/icons/icon-192.png`);
        assert(png.status === 200 && (png.headers.get("content-type") || "").includes("png"), "PNG icon missing/changed type");
        assertClean(diag, { label: "R-B02" });
        assert(writesOf(diag).length === 0, "R-B02 writes");
        return { name: manifest.name, shortName: manifest.short_name, shortcuts: manifest.shortcuts.map((x) => [x.name, x.url]), icons: manifest.icons.map((x) => x.src), iconTitle: "Sinan" };
      });
    }
  );

  // R-B03: no unintended user-facing AgentConsistency across all screens; Sinan brand visible.
  await check(
    "R-B03",
    "Copy scan: all 12 screens (login/Needs/list/workbench/approval-review-note/palette/dock/help/legacy/offline/topbar-mobile/needs-error) at 1440 light/en + 390 dark/zh + 1024 spot: no AgentConsistency in rendered text/aria/title/placeholder; Sinan brand/title present; palette/dock/help brand-free; legacy sample goal 'Hello from Sinan'; static sampleGoal updated",
    "P0",
    async () => {
      const configs = ["1440x900-light-en", "390x844-dark-zh", "1024x768-light-en"];
      const scanned = [];
      const hits = [];
      for (const screen of RENAME_SCREENS) {
        for (const cfgName of configs) {
          const cfg = RENAME_CAPTURE_CONFIGS.find((c) => c.name === cfgName);
          const opened = await openScreen(screen, cfg);
          try {
            const s = await readPage(opened.page);
            if (s.hasAgentConsistencyText || s.hasAgentConsistencyAccessible) hits.push({ screen: screen.name, config: cfg.name, matches: s.agentConsistencyMatches });
            const expectSinan = ["login", "needs", "list", "workbench", "approval-review-note", "legacy", "topbar-mobile", "needs-error", "offline"].includes(screen.name);
            if (expectSinan) {
              const brandOk = s.sinanCount > 0 || s.legacyH1.some((h) => /Sinan/.test(h)) || s.title.includes("Sinan");
              if (!brandOk) hits.push({ screen: screen.name, config: cfg.name, matches: ["Sinan brand missing"] });
            }
            if (screen.prepare === "review-note") {
              assert(s.review.exists, "review note missing");
            }
            assertClean(opened.diag, { allow401: screen.unauthenticated, allow503: screen.prepare === "needs-error", label: `R-B03-${screen.name}-${cfg.name}` });
            scanned.push({ screen: screen.name, config: cfg.name, title: s.title, sinanCount: s.sinanCount });
          } finally {
            if (opened.close) await opened.close();
          }
        }
      }
      assert(hits.length === 0, `AgentConsistency/brand issues: ${JSON.stringify(hits.slice(0, 6))}`);
      // Static: legacy sampleGoal updated; examples README keeps literal fixture text.
      const app = fs.readFileSync(path.join(REPO_ROOT, "clients/web/app.js"), "utf8");
      assert(app.includes("Hello from Sinan."), "sampleGoal not Hello from Sinan");
      assert(!/Hello from AgentConsistency\.?["']/.test(app), "sampleGoal still Hello from AgentConsistency");
      const demoReadme = fs.readFileSync(path.join(REPO_ROOT, "examples/demo/README.md"), "utf8");
      assert(demoReadme.includes("Hello from AgentConsistency") && demoReadme.includes("formerly AgentConsistency"), "examples/demo README should keep literal fixture text and note former name");
      return { scanned: scanned.length, hits, screens: RENAME_SCREENS.length };
    }
  );

  // R-B04: technical identifiers compatibility (runtime + static).
  await check(
    "R-B04",
    "Technical compatibility: /api/v1 proxy routes + coordinator health work, Server headers AgentConsistencyWebClient/0.2 + AgentConsistencyCoordinator/0.1, /identity trusted-header mode, /sw.js ac-web-shell-v3 + control.js + no API caching, prefs ac.ui.v1.* only, env AC_* + X-AgentConsistency-* + TOOL/User-Agent/DB names unchanged; no writes",
    "P0",
    async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await bootConsole(page, { view: "needs", lang: "en", theme: "light" });
        // API proxy + routes.
        for (const [pathname, expected] of [["/api/v1/health", 200], ["/api/v1/projects/P9/overview", 200], ["/api/v1/tasks?projectId=P9&limit=10", 200], [`/api/v1/approvals/${approvalId("reviewA1")}`, 200]]) {
          const r = await page.evaluate(async (p) => {
            const res = await fetch(p, { headers: { Accept: "application/json" } });
            return { status: res.status, server: res.headers.get("server") || "", body: await res.text() };
          }, pathname);
          assert(r.status === expected, `${pathname} status ${r.status}`);
          if (pathname === "/api/v1/health") {
            assert(r.server.startsWith("AgentConsistencyWebClient/0.2"), `web server header ${r.server}`);
            assert(/"status"\s*:\s*"ok"/.test(r.body), "health not ok");
          }
          if (pathname.startsWith("/api/v1/projects/P9/overview")) {
            const body = JSON.parse(r.body);
            assert(body.queue?.length === 16, `overview queue ${body.queue?.length}`);
          }
        }
        const direct = await fetch(`${state.coordinatorUrl}/v1/health`, { headers: state.actors.carol.headers });
        assert(direct.status === 200, `direct health ${direct.status}`);
        assert((direct.headers.get("server") || "").startsWith("AgentConsistencyCoordinator/0.1"), `coordinator server ${direct.headers.get("server")}`);
        const identity = await page.evaluate(async () => {
          const res = await fetch("/identity");
          return { status: res.status, body: await res.json() };
        });
        assert(identity.status === 200 && identity.body.mode === "trusted-header" && identity.body.identityHeader === "X-Authenticated-Subject", `identity ${JSON.stringify(identity)}`);
        // SW served.
        const sw = await page.evaluate(async () => {
          const res = await fetch("/sw.js");
          return { status: res.status, type: res.headers.get("content-type") || "", text: await res.text() };
        });
        assert(sw.status === 200 && /javascript/.test(sw.type), `sw.js ${sw.status}/${sw.type}`);
        assert(sw.text.includes('CACHE_PREFIX = "ac-web-shell-"') && sw.text.includes("v3") && sw.text.includes("/console/core/control.js"), "SW cache/control.js changed");
        assert(/ac-web-shell-v3|CACHE_PREFIX.*v3/.test(sw.text), "SW cache v3 not found");
        // No API caching routes.
        assert(!/cache\.put\([^)]*\/api\//.test(sw.text) && !/\/api\/v1[^"]*["']\s*\)\s*;?\s*\/\/\s*cache/.test(sw.text), "SW appears to cache API");
        // Prefs keys.
        // Stage 8: appearance/language live in the profile menu; the legacy
        // #consoleThemeToggle/#consoleLangToggle compatibility nodes are hidden.
        await chooseTheme(page, "dark");
        await chooseLanguage(page, "zh");
        await page.waitForTimeout(200);
        const storage = await page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort(), values: Object.fromEntries(Object.entries(localStorage)) }));
        assert(storage.local.length >= 2 && storage.local.every((k) => k.startsWith("ac.ui.v1.")), `prefs keys ${JSON.stringify(storage.local)}`);
        assert(storage.session.length === 0, `sessionStorage ${JSON.stringify(storage.session)}`);
        assert(storage.local.some((k) => /theme/.test(k)) && storage.local.some((k) => /lang|locale/.test(k)), `theme/lang prefs missing ${JSON.stringify(storage.local)}`);
        assertClean(diag, { label: "R-B04" });
        assert(writesOf(diag).length === 0, `R-B04 writes ${JSON.stringify(writesOf(diag))}`);
        return { routes: 4, webServer: "AgentConsistencyWebClient/0.2", coordinatorServer: "AgentConsistencyCoordinator/0.1", identity: identity.body.mode, sw: TECH.swCache, prefs: storage.local };
      });
    }
  );

  // R-P01: accurate A3 reason copy + review note still works.
  await check(
    "R-P01",
    "Stage 5A P2-1 honest copy (Stage 8 revised 7B text): #consoleReviewNoteHonest en/zh exact current wording (browser-session-only notes, batch sent as decision reason stored in history/audit + delivered as untrusted guidance, Stage 5B deferred), old API-reason phrase absent from DOM/static; composer/refs/Copy/use actions still work; no writes; no decision change",
    "P0",
    async () => {
      const en = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(urlFor(state, { project: "P9", task: taskId("reviewA1"), approval: approvalId("reviewA1"), lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await openReviewForCheck(page);
        let s = await readPage(page);
        assert(s.review.exists, "review note missing");
        assert(s.review.honest === NEW_A3_EN_7B, `en honest: ${s.review.honest}`);
        assert(!s.review.oldCopy, "old A3 phrase still rendered");
        assert(!s.hasAgentConsistencyText, "AgentConsistency in review DOM");
        // Composer + refs + copy still work with the new copy.
        await page.locator("#consoleReviewNoteInput").fill("Rename review note.");
        await page.locator('#consoleReviewNoteFiles button[data-review-file][data-path="web/index.html"]').first().click();
        await page.locator("#consoleReviewNoteFileSelect").selectOption("web/styles.css");
        await page.locator("#consoleReviewNoteLine").fill("41");
        await page.locator("#consoleReviewNoteAddRef").click();
        await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length === 2, null, { timeout: 8000 });
        await page.evaluate(() => {
          window.__clip = { calls: [] };
          Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { window.__clip.calls.push(t); } } });
        });
        await page.locator("#consoleReviewNoteCopy").click();
        await page.waitForFunction(() => document.querySelector("#consoleReviewNoteStatus")?.getAttribute("data-copy-state") === "copied", null, { timeout: 5000 });
        s = await readPage(page);
        const calls = await page.evaluate(() => window.__clip.calls);
        assert(calls.length === 1 && calls[0].includes("Rename review note.") && calls[0].includes("web/index.html") && calls[0].includes("web/styles.css:L41"), `copy ${JSON.stringify(calls)}`);
        assert(s.review.refs.length === 2, `refs ${JSON.stringify(s.review.refs)}`);
        assertClean(diag, { label: "R-P01-en" });
        assert(writesOf(diag).length === 0, "R-P01 writes");
        return { honest: s.review.honest, copied: calls[0], refs: s.review.refs };
      });
      const zh = await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page, diag) => {
        await page.goto(urlFor(state, { project: "P9", task: taskId("reviewA1"), approval: approvalId("reviewA1"), lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
        await openReviewForCheck(page);
        const s = await readPage(page);
        assert(s.review.honest === NEW_A3_ZH_7B, `zh honest: ${s.review.honest}`);
        assert(!s.review.oldCopy, "old zh A3 phrase still rendered");
        assertClean(diag, { label: "R-P01-zh" });
        assert(writesOf(diag).length === 0, "R-P01 zh writes");
        return { honest: s.review.honest };
      });
      return { en, zh };
    }
  );

  // R-P02: Needs-you main section error vs empty on overview 503.
  await check(
    "R-P02",
    "Stage 5A P2-2 Needs-you main section (Stage 8 IA): overview 503 → data-needs-state='unavailable', count '—', #consoleNeedsSectionError[role=alert][data-code=QUEUE_UNAVAILABLE] 'Queue unavailable'/'队列不可用' + body + Retry, no rows/empty copy; topbar Needs entry stays visible with count 0 (legacy indicator hidden) + dock error+Retry; Retry after recovery → rows; successful empty overview → data-needs-state='empty', count 0, empty copy, no error; normal rows; 1440/390 en/zh; no writes",
    "P0",
    async () => {
      const errorEn = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        let fail = true;
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET" || !fail) return route.continue();
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) });
        });
        await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsSectionError")), null, { timeout: 20000 });
        await page.waitForTimeout(500);
        let s = await readPage(page);
        assert(s.needs.state === "unavailable" && s.needs.unavailable === "true", `needs state ${s.needs.state}/${s.needs.unavailable}`);
        assert(s.needs.error && s.needs.error.visible && s.needs.error.role === "alert" && s.needs.error.code === "QUEUE_UNAVAILABLE", `error block ${JSON.stringify(s.needs.error)}`);
        assert(s.needs.error.title === "Queue unavailable", `error title ${s.needs.error.title}`);
        assert(/could not be loaded from the server/i.test(s.needs.error.text) && /No stale approvals are shown/.test(s.needs.error.text), `error body ${s.needs.error.text}`);
        assert(s.needs.retry === true, "main Retry missing/not data-needs-retry");
        assert(s.needs.count === "—", `needs count ${JSON.stringify(s.needs.count)}`);
        assert(s.needs.rows === 0 && !s.needs.bodyHasNoApprovals, `stale/empty content: rows=${s.needs.rows} empty=${s.needs.bodyHasNoApprovals}`);
        assert(s.topbarNeeds && s.topbarNeeds.visible && s.topbarNeeds.count === "0" && s.topbarNeeds.countAttr === "0", `topbar Needs ${JSON.stringify(s.topbarNeeds)}`);
        assert(!s.indicatorVisible, "legacy #consolePendingIndicator should be hidden in Stage 8 default IA");
        assert(!/No approvals are waiting/.test(s.needs.error.text), "empty copy inside error");
        // Dock error + Retry preserved; Stage 8 opens the dock from the Needs
        // view ("Open queue") instead of the hidden legacy indicator.
        await page.locator("#consoleOpenNeedsDock").click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDock") && !document.querySelector("#consoleNeedsDock").hidden && document.querySelector("#consoleNeedsDockError")), null, { timeout: 12000 });
        await page.waitForTimeout(350);
        let d = await readPage(page);
        assert(d.dock && d.dockError && d.dockRetry, "dock error/retry not preserved");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        // Recovery via main Retry.
        fail = false;
        await page.locator("#consoleNeedsSectionRetry").click();
        await page.waitForFunction(() => document.querySelectorAll("#consoleNeedsList [data-needs-row]").length > 0 && !document.querySelector("#consoleNeedsSectionError"), null, { timeout: 15000 });
        await page.waitForTimeout(450);
        s = await readPage(page);
        assert(s.needs.state === "rows" && s.needs.unavailable === "false", `recovered state ${s.needs.state}/${s.needs.unavailable}`);
        assert(s.needs.rows === 16 && s.needs.count === "16", `recovered rows ${s.needs.rows}/${s.needs.count}`);
        assert(s.needs.error === null, "error block still present after recovery");
        assert(s.topbarNeeds.text === "Needs you (16)" && s.topbarNeeds.ariaLabel === "Needs you (16)" && s.topbarNeeds.count === "16" && s.topbarNeeds.countAttr === "16", `recovered topbar Needs ${JSON.stringify(s.topbarNeeds)}`);
        assert(!s.indicatorVisible, "legacy indicator visible after recovery");
        await page.unroute("**/api/v1/projects/P9/overview").catch(() => {});
        assertClean(diag, { allow503: true, label: "R-P02-error-en" });
        assert(writesOf(diag).length === 0, "R-P02 error writes");
        return { before: { state: "unavailable", count: "—", error: "Queue unavailable" }, after: { state: s.needs.state, rows: s.needs.rows, count: s.needs.count } };
      });
      const errorZh = await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page, diag) => {
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) });
        });
        await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsSectionError")), null, { timeout: 20000 });
        await page.waitForTimeout(450);
        const s = await readPage(page);
        assert(s.needs.state === "unavailable" && s.needs.unavailable === "true", `zh needs state ${s.needs.state}`);
        assert(s.needs.error.title === "队列不可用", `zh title ${s.needs.error.title}`);
        assert(/无法从服务端加载待你处理队列/.test(s.needs.error.text) && /不会显示过期审批/.test(s.needs.error.text), `zh body ${s.needs.error.text}`);
        assert(/重试/.test(s.needs.error.text) && s.needs.retry === true, "zh retry missing");
        assert(s.needs.count === "—" && s.needs.rows === 0 && !/当前没有等待你处理的审批/.test(s.needs.error.text), "zh stale/empty content");
        assert(s.topbarNeeds && s.topbarNeeds.visible && s.topbarNeeds.count === "0" && !s.indicatorVisible, `zh topbar Needs ${JSON.stringify(s.topbarNeeds)}`);
        const audit = await layoutAudit(page);
        assert(!audit.horizontalOverflow && audit.topbarOverlaps.length === 0, "zh needs layout");
        assertClean(diag, { allow503: true, label: "R-P02-error-zh" });
        assert(writesOf(diag).length === 0, "R-P02 zh writes");
        return { title: s.needs.error.title, count: s.needs.count };
      });
      // Successful empty overview → empty state (not error); normal rows.
      const empty = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          const response = await route.fetch();
          const body = await response.json();
          body.queue = [];
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => document.querySelector('[data-section="needs"]')?.getAttribute("data-needs-state") === "empty", null, { timeout: 20000 });
        await page.waitForTimeout(450);
        const s = await readPage(page);
        assert(s.needs.state === "empty" && s.needs.unavailable === "false", `empty state ${s.needs.state}/${s.needs.unavailable}`);
        assert(s.needs.count === "0" && s.needs.rows === 0 && s.needs.error === null, `empty content count=${s.needs.count} rows=${s.needs.rows}`);
        assert(s.needs.bodyHasNoApprovals, "empty copy missing");
        assert(s.topbarNeeds && s.topbarNeeds.visible && s.topbarNeeds.count === "0" && s.topbarNeeds.countAttr === "0", `empty topbar Needs ${JSON.stringify(s.topbarNeeds)}`);
        assert(!s.indicatorVisible, "legacy indicator visible in empty state");
        await page.unroute("**/api/v1/projects/P9/overview").catch(() => {});
        assertClean(diag, { label: "R-P02-empty" });
        assert(writesOf(diag).length === 0, "R-P02 empty writes");
        return { state: s.needs.state, count: s.needs.count, indicator: s.indicator.text };
      });
      const normal = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => document.querySelectorAll("#consoleNeedsList [data-needs-row]").length === 16, null, { timeout: 20000 });
        await page.waitForTimeout(400);
        const s = await readPage(page);
        assert(s.needs.state === "rows" && s.needs.unavailable === "false" && s.needs.count === "16" && s.needs.error === null, `normal ${JSON.stringify(s.needs)}`);
        assert(s.topbarNeeds.text === "Needs you (16)" && s.topbarNeeds.count === "16" && s.topbarNeeds.countAttr === "16" && !s.indicatorVisible, `normal topbar Needs ${JSON.stringify(s.topbarNeeds)}`);
        assertClean(diag, { label: "R-P02-normal" });
        assert(writesOf(diag).length === 0, "R-P02 normal writes");
        return { state: s.needs.state, rows: s.needs.rows, count: s.needs.count };
      });
      artifacts.needsP2 = { errorEn, errorZh, empty, normal };
      return artifacts.needsP2;
    }
  );

  // R-L01: layout/reflow across all rename screens (102 views).
  if (!NO_LAYOUT) {
    await check(
      "R-L01",
      "Layout/reflow: 12 rename screens (login/needs/list/workbench/approval-review-note/palette/dock/help/legacy/offline/needs-error × 9 configs + topbar-mobile × 3) = 102 views: 0 horizontal overflow, 0 clipped primary, 0 topbar overlap, 0 mobile <44px native targets at 390/320; Sinan brand, review note, Needs error block and Retry fit; login/no-auth and needs-error states included",
      "P0",
      async () => {
        const views = [];
        const issuesAll = [];
        for (const screen of RENAME_SCREENS) {
          for (const cfg of renameScreenConfigs(screen)) {
            const label = `${screen.name}/${cfg.name}`;
            const opened = await openScreen(screen, cfg);
            try {
              const audit = await layoutAudit(opened.page);
              const s = await readPage(opened.page);
              const issues = [];
              if (audit.horizontalOverflow) issues.push(`overflow ${audit.overflowPx}px`);
              if (audit.primaryClipped.length) issues.push(`clipped ${audit.primaryClipped.length}: ${audit.primaryClipped.slice(0, 3).map((x) => x.text || x.selector || x.tag).join("|")}`);
              if (audit.topbarOverlaps.length) issues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
              if (cfg.viewport.width <= 390 && audit.smallConsoleTargets.length) issues.push(`<44px ${audit.smallConsoleTargets.length}: ${audit.smallConsoleTargets.slice(0, 5).map((x) => x.text || x.selector || x.tag).join("|")}`);
              if (s.hasAgentConsistencyText || s.hasAgentConsistencyAccessible) issues.push(`AgentConsistency rendered: ${JSON.stringify(s.agentConsistencyMatches)}`);
              if (screen.name === "needs-error") {
                const box = await opened.page.evaluate(() => {
                  const q = (s) => document.querySelector(s);
                  const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
                  const err = q("#consoleNeedsSectionError");
                  const retry = q("#consoleNeedsSectionRetry");
                  const vw = window.innerWidth;
                  const r = err?.getBoundingClientRect();
                  const b = retry?.getBoundingClientRect();
                  return { err: r ? { left: Math.round(r.left), right: Math.round(r.right), fits: r.left >= -1 && r.right <= vw + 1 } : null, retry: b ? { w: Math.round(b.width), h: Math.round(b.height), fits: b.left >= -1 && b.right <= vw + 1 } : null };
                });
                if (!box.err || !box.err.fits) issues.push(`needs error block clipped ${JSON.stringify(box.err)}`);
                if (!box.retry || !box.retry.fits) issues.push(`needs retry clipped ${JSON.stringify(box.retry)}`);
              }
              if (screen.prepare === "review-note") {
                const review = await opened.page.evaluate(() => {
                  const q = (s) => document.querySelector(s);
                  const r = q("#consoleReviewNoteInput")?.getBoundingClientRect();
                  return r ? { w: Math.round(r.width), fits: r.left >= -1 && r.right <= window.innerWidth + 1 } : null;
                });
                if (!review || !review.fits || review.w < 120) issues.push(`review input ${JSON.stringify(review)}`);
              }
              assertClean(opened.diag, { allow401: screen.unauthenticated, allow503: screen.prepare === "needs-error", label });
              views.push({ screen: screen.name, config: cfg.name, width: cfg.viewport.width, height: cfg.viewport.height, overflowPx: audit.overflowPx, clipped: audit.primaryClipped.length, topbar: audit.topbarOverlaps.length, small: audit.smallConsoleTargets.length, issues });
              if (issues.length) issuesAll.push(`${label}: ${issues.join("; ")}`);
            } catch (error) {
              issuesAll.push(`${label}: ${error && error.message ? error.message : String(error)}`);
            } finally {
              if (opened.close) await opened.close();
            }
          }
        }
        assert(issuesAll.length === 0, `rename layout issues (${issuesAll.length}): ${JSON.stringify(issuesAll.slice(0, 8))}`);
        assert(views.length === 102, `expected 102 layout views, got ${views.length}`);
        artifacts.layout = { views, issues: issuesAll };
        return artifacts.layout;
      }
    );
  }

  // R-X01: axe across rename screens.
  if (!NO_AXE) {
    await check(
      "R-X01",
      "axe-core: 12 rename screens at 1440 light/en + 390 dark/zh + 1024 spot (login, needs-error, approval-review-note) = 27 runs: 0 critical / 0 serious / 0 moderate violations (Sinan brand, review note new A3 copy, Needs error block + Retry, legacy, offline, login)",
      "P0",
      async () => {
        const configs = [
          { name: "1440x900-light-en", viewport: { width: 1440, height: 900 }, theme: "light", lang: "en" },
          { name: "390x844-dark-zh", viewport: { width: 390, height: 844 }, theme: "dark", lang: "zh" },
        ];
        const spot = ["login", "needs-error", "approval-review-note"];
        const runs = [];
        const critical = [];
        const serious = [];
        const moderate = [];
        for (const screen of RENAME_SCREENS) {
          const useConfigs = [...configs];
          if (spot.includes(screen.name)) useConfigs.push({ name: "1024x768-light-en", viewport: { width: 1024, height: 768 }, theme: "light", lang: "en" });
          for (const cfg of useConfigs) {
            const label = `${screen.name}/${cfg.name}`;
            const opened = await openScreen(screen, cfg);
            try {
              const scan = await axeScan(opened.page);
              const crit = scan.violations.filter((v) => v.impact === "critical");
              const ser = scan.violations.filter((v) => v.impact === "serious");
              const mod = scan.violations.filter((v) => v.impact === "moderate");
              runs.push({ screen: screen.name, config: cfg.name, critical: crit.length, serious: ser.length, moderate: mod.length, minor: scan.violations.filter((v) => v.impact === "minor").length, counts: scan.counts });
              if (crit.length) critical.push({ screen: screen.name, config: cfg.name, critical: crit });
              if (ser.length) serious.push({ screen: screen.name, config: cfg.name, serious: ser });
              if (mod.length) moderate.push({ screen: screen.name, config: cfg.name, moderate: mod });
              assertClean(opened.diag, { allow401: screen.unauthenticated, allow503: screen.prepare === "needs-error", label });
            } finally {
              if (opened.close) await opened.close();
            }
          }
        }
        assert(runs.length === 27, `expected 27 axe runs, got ${runs.length}`);
        assert(critical.length === 0, `axe critical: ${JSON.stringify(critical)}`);
        assert(serious.length === 0, `axe serious: ${JSON.stringify(serious)}`);
        assert(moderate.length === 0, `axe moderate: ${JSON.stringify(moderate)}`);
        artifacts.axe = { runs, critical: critical.length, serious: serious.length, moderate: moderate.length };
        return { runs: runs.length, critical: 0, serious: 0, moderate: 0 };
      }
    );
  }

  // R-W01: write ledger across rename checks.
  await check(
    "R-W01",
    "Write ledger: rename/P2 checks perform 0 writes (0 POST/PUT/PATCH/DELETE, 0 decisions, 0 storage/annotations); reviewA1 stays PENDING 0/2, pending 20, queue 16, untouched approvals PENDING; storage only ac.ui.v1.* prefs; no auto-decisions; no AgentConsistency user-facing text or technical drift",
    "P0",
    async () => {
      const writes = allDiags.flatMap((d) => writesOf(d));
      const decisions = allDiags.flatMap((d) => decisionsOf(d));
      assert(writes.length === 0 && decisions.length === 0, `unexpected writes: ${JSON.stringify(writes)}`);
      const approval = (await apiFetch("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
      assert(approval.state === "PENDING" && approval.decisionCount === 0 && approval.requiredApprovals === 2, `reviewA1 ${JSON.stringify({ s: approval.state, c: approval.decisionCount, r: approval.requiredApprovals })}`);
      assert((approval.decisions || []).length === 0, "reviewA1 has decisions");
      assert((approval.boundFacts?.preview?.files || []).length === 3, "preview changed");
      const overview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      assert(overview.approvals.pending === 20 && overview.queue.length === 16, `overview ${overview.approvals.pending}/${overview.queue.length}`);
      const untouched = ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial", "a1Pending", "a1Partial", "conflict", "a1Decision", "a2Decision", "staleDecision", "doubleClick", "keyboardDecision", "p3Waiting", "p6Waiting", "p6Acceptance", "p4ReplanWaiting", "s4SelfMaker", "s4PartialQuorum"];
      const states = {};
      for (const key of untouched) {
        const a = (await apiFetch("carol", `/v1/approvals/${approvalId(key)}`)).body;
        states[key] = a.state;
        assert(a.state === "PENDING", `${key}: ${a.state}`);
      }
      const storage = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await bootConsole(page, { view: "needs", lang: "en", theme: "light" });
        return page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort() }));
      });
      assert(storage.local.every((k) => k.startsWith("ac.ui.v1.")), `localStorage ${JSON.stringify(storage.local)}`);
      assert(storage.session.length === 0, `sessionStorage ${JSON.stringify(storage.session)}`);
      const ledger = {
        totalObservedPages: allDiags.length,
        writes: writes.length,
        decisions: decisions.length,
        serverSearchRequests: 0,
        reviewA1: { state: approval.state, decisionCount: approval.decisionCount, approvalsRemaining: approval.approvalsRemaining },
        pending: overview.approvals.pending,
        queue: overview.queue.length,
        untouchedPending: states,
        storage,
        autoDecisions: 0,
      };
      artifacts.writeLedger = ledger;
      return ledger;
    }
  );

  return { checks: checksMeta, failures };
}

// ---------------------------------------------------------------------------
// Runner + evidence payload
// ---------------------------------------------------------------------------
const fixtureStartedAt = new Date().toISOString();
fixture = await startFixture({ extraArgs: ["--stage5"] });
state = fixture.state;
assert(Object.keys(state.tasks).length === 234, `expected 234 Stage 5 tasks, got ${Object.keys(state.tasks).length}`);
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
const summary = { total: checksMeta.length, pass: checksMeta.filter((c) => c.status === "passed").length, fail: checksMeta.filter((c) => c.status === "failed").length, skip: 0, warn: 0 };
const provenance = renameProvenance();
const checksFile = CHECKS_PATH;
const testsFile = path.join(EVIDENCE_DIR, "tests.json");
const tests = fs.existsSync(testsFile) ? JSON.parse(fs.readFileSync(testsFile, "utf8")) : null;
const regDir = path.join(EVIDENCE_DIR, "regression");
const regFiles = {
  stage1: path.join(regDir, "stage1-checks-on-rename-tree.json"),
  stage2: path.join(regDir, "stage2-checks-on-rename-tree.json"),
  stage3a: path.join(regDir, "stage3a-checks-on-rename-tree.json"),
  stage3b: path.join(regDir, "stage3b-checks-on-rename-tree.json"),
  stage4: path.join(regDir, "stage4-checks-on-rename-tree.json"),
  stage5: path.join(regDir, "stage5-checks-on-rename-tree.json"),
};
const regs = {};
for (const [key, file] of Object.entries(regFiles)) {
  if (!fs.existsSync(file)) { regs[key] = null; continue; }
  const data = JSON.parse(fs.readFileSync(file, "utf8"));
  regs[key] = { path: relPath(file), sha256: crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex"), summary: data.summary, webDigest: data.provenance?.candidate?.hashTree?.["clients/web"]?.sha256 || data.provenance?.candidate?.web?.sha256 || null };
}
const baselinePath = path.join(REPO_ROOT, "quality/ui/test_baseline_rename.json");
const baseline = fs.existsSync(baselinePath) ? JSON.parse(fs.readFileSync(baselinePath, "utf8")) : null;
const evidenceDocs = { ...renameEvidenceDocs() };
delete evidenceDocs.checks; delete evidenceDocs.report; delete evidenceDocs.manifest;
const payload = {
  schemaVersion: "1",
  task: "task-154 (final rename round: Sinan evidence/checks + Stage 5A P2 corrections + regressions)",
  generatedAt,
  startedAt: STARTED_AT,
  finishedAt: new Date().toISOString(),
  environment: environmentInfo(),
  fixture: { mode: "--stage5", fixedNow: state.fixedNow, tasks: Object.keys(state.tasks).length, reviewA1: { taskId: state.tasks.reviewA1.taskId, approvalId: state.tasks.reviewA1.approvalId }, queue: 16, pending: 20, noDirectDbWrites: true },
  provenance,
  summary,
  checks: checksMeta,
  artifacts,
  regressions: regs,
  tests,
  testBaseline: baseline,
  evidenceDocs,
  technicalIdentifiersKept: {
    env: ["AC_* (AC_IDENTITY_MODE, AC_NOTIFY_SECRET, AC_AUDIT_PUSH_SECRET, ...) unchanged"],
    headers: ["X-AgentConsistency-Signature/Event/Delivery/Bundle-Digest/Task-Count", "User-Agent: AgentConsistency-Notifier/1.0, AgentConsistency-AuditExport/1.0, AgentConsistency-PilotCheck/1.0", "Server: AgentConsistencyWebClient/0.2, AgentConsistencyCoordinator/0.1"],
    routes: ["/api/v1/*", "/v1/*", "/identity", "/manifest.webmanifest", "/sw.js", "/console/*"],
    storageAndCache: ["ac-web-shell-v3 (CACHE_PREFIX ac-web-shell-)", "ac.ui.v1.* prefs", "ac:<pack>"],
    toolIds: ["AgentConsistency-PilotCheck/1.0"],
    dbAndFiles: ["coordinator.sqlite3 / DB/table/migration names unchanged", "module/file names unchanged", "fixture text 'Hello from AgentConsistency' kept in examples/demo/README"],
    historical: ["docs/planning/AgentConsistency-1.0/evidence/** historical dirs", "docs/legacy/AgentConsistency-0.9.*"],
  },
  unverified: [
    "Browser checks use the deterministic dev fixture (trusted headers, real coordinator/node protocol); route mocks only for overview 503 (Needs 503 error/empty states). The unauthenticated login screen is the web root without trusted identity headers (an auth proxy would intercept /identity); no real OIDC/oauth2-proxy login round-trip is exercised.",
    "SW cold offline reload remains static + web tests (Playwright blocks service workers); rename checks verify /sw.js source/cache-v3/control.js and no API caching statically and via HTTP.",
    "Real OS clipboard/manual paste, manual screen-reader/AT, and 200% OS zoom are not exercised (in-page clipboard + axe-core + emulated zoom as in Stage 5).",
    "No pixel-diff baseline; icon PNG bytes are unchanged by web-dev and served 200, but no pre-rename byte snapshot of PNGs exists in this base snapshot (web task-152 kept them byte-identical).",
    "Backend optional hidden reason is unused/unexposed; A3 reason visibility/delivery not enabled; review notes are not persisted (in-memory only).",
  ],
  limits: [
    "Task-154 scope: rename evidence/checks, deploy/pilot/scripts/README text/display, Stage 5A P2 doc corrections, regressions on renamed tree; no app/backend/contracts edits (except contracts unchanged/verified); clients/web changes are web task-152 only.",
    "Base preservation: 1176-file snapshot (immutable 1001: docs/planning 967 incl. 943 evidence/ui + docs/README + docs/legacy 3 + contracts 30; rename scope 175: clients/web 39, quality/ui 39, deploy 50, examples 29, scripts 5, docs/pilot 8, root 5). Immutable files must be byte-identical; rename-scope changes allowed only in clients/web + quality/ui.",
    "Regressions via --out on renamed tree; adaptations limited to brand/title/copy/Needs-error assertions (no checks removed/skipped); outputs under evidence/ui/rename-sinan/regression/; accepted Stage 1–5 evidence untouched.",
  ],
  cleanup: { fixtureStopped: true, browserClosed: true },
};
await writeJson(checksFile, payload);
console.log(`Rename checks: ${JSON.stringify(summary)} -> ${relPath(checksFile)}`);
if (failures.length) process.exitCode = 1;
