#!/usr/bin/env node
/*
 * Stage 17A — A1 CORRECTION real-browser approval E2E helper (task-216).
 *
 * Real path only: system Chrome (Playwright) -> real Keycloak 26 login form ->
 * oauth2-proxy -> Caddy -> real web/coordinator on the isolated
 * `run_oidc_smoke.sh --idp keycloak` stack. No page.route(), no fixed clock,
 * no fixture server, no injected data.
 *
 * It logs in as carol (P9 + role:P9:approver via real Keycloak groups), opens
 * the Stage 8 default Approvals view for a pending **CORRECTION (A1)** approval
 * created through the real node-token POST /v1/runs/{run}/approvals route,
 * records facts + screenshot, clicks the direct primary "Approve correction"
 * (CORRECT), and records the real decision, task transition
 * (WAITING_DECISION -> CORRECTING) and events.
 *
 * Evidence goes to a NEW directory (STAGE17_A1_EVIDENCE_DIR, e.g.
 * evidence/ui/stage8r/a1-correction/); Stage 8R FINAL evidence is not touched.
 *
 * The isolated stack's public URL and Keycloak issuer use test hostnames
 * (sinan.smoke.test, keycloak): Chrome is launched with --host-resolver-rules
 * mapping them to 127.0.0.1 (temp TCP relays 443/8080 from the smoke block) and
 * --no-proxy-server so the host's HTTP proxy cannot intercept them. TLS is the
 * self-signed test cert (ignoreHTTPSErrors only). These are test-host routing
 * aids, not request interception / route mocking.
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { launchBrowser } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

function requiredEnv(name) {
  const value = process.env[name];
  if (!value) throw new Error(`missing env ${name}`);
  return value;
}

const BASE = requiredEnv("STAGE17_A1_BASE_URL");
const TASK_ID = requiredEnv("STAGE17_A1_TASK_ID");
const APPROVAL_ID = requiredEnv("STAGE17_A1_APPROVAL_ID");
const EVIDENCE = requiredEnv("STAGE17_A1_EVIDENCE_DIR");
const CAROL_USER = process.env.STAGE17_A1_CAROL_USER || "carol";
const CAROL_PASSWORD = requiredEnv("STAGE17_A1_CAROL_PASSWORD");

const APP_URL = new URL(BASE);
const APP_HOST = APP_URL.hostname;
const TARGET_URL = `${BASE.replace(/\/$/, "")}/?project=P9&task=${encodeURIComponent(TASK_ID)}&approval=${encodeURIComponent(APPROVAL_ID)}&lang=en&theme=light`;
const SCREEN_DIR = path.join(EVIDENCE, "screens");
const API_DIR = path.join(EVIDENCE, "api");
fs.mkdirSync(SCREEN_DIR, { recursive: true });
fs.mkdirSync(API_DIR, { recursive: true });

const checks = [];
const logLines = [];
function log(line) { logLines.push(String(line)); }
function check(name, ok, detail = "") {
  checks.push({ name, ok: Boolean(ok), detail });
  log(`[${ok ? "PASS" : "FAIL"}] ${name}${detail === "" ? "" : " — " + String(detail).slice(0, 300)}`);
  return Boolean(ok);
}
function sha256File(file) { return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex"); }
function safeUrl(u) { try { const x = new URL(u); return x.origin + x.pathname; } catch { return "invalid"; } }

const API = {};
async function apiGet(page, rel) {
  const result = await page.evaluate(async (r) => {
    const res = await fetch(r, { headers: { Accept: "application/json" }, credentials: "same-origin" });
    return { status: res.status, text: await res.text() };
  }, rel);
  API[rel] = result;
  return result;
}
async function pollApi(page, rel, predicate, timeoutMs = 20000) {
  const start = Date.now();
  let parsed = null;
  while (Date.now() - start < timeoutMs) {
    const res = await apiGet(page, rel);
    try { parsed = JSON.parse(res.text); } catch { parsed = null; }
    if (res.status === 200 && parsed && predicate(parsed)) return parsed;
    await page.waitForTimeout(350);
  }
  return parsed;
}

function defaultFacts(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const vis = (e) => Boolean(e && e.getClientRects && e.getClientRects().length > 0 && !e.hidden);
    const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
    const text = t(document.querySelector("#consoleRoot")) || t(document.body);
    const primary = [...document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"][data-positive-choice="true"]')].filter(vis);
    const choices = [...document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]')].filter(vis);
    const technical = q("#consoleApprovalTechnicalDetails");
    const tokens = {};
    const patterns = {
      "task-id": /\btask-[0-9a-f]{8,}\b/gi,
      "approval-id": /\bapproval-[0-9a-f]{8,}\b/gi,
      "run-id": /\brun-[0-9a-f]{8,}\b/gi,
      "command-id": /\b(?:cmd|command)-[0-9a-f]{8,}\b/gi,
      "node-id": /\bnode\s+N\d+\b/gi,
      "rev": /\brev\s*\d+\b/gi,
      "epoch": /\bepoch\s*\d+\b/gi,
      "sha256": /\bsha256:[0-9a-f]{6,}/gi,
      "PENDING": /\bPENDING\b/g,
      "boundDigest": /\bboundDigest\b|bound digest/gi,
    };
    for (const [name, re] of Object.entries(patterns)) {
      const m = text.match(re) || [];
      if (m.length) tokens[name] = m.length;
    }
    return {
      urlPath: location.pathname,
      titleText: t(q("#consoleApprovalDetailTitle")),
      bodyText: text.slice(0, 1600),
      primaryCount: primary.length,
      primaryLabels: primary.map((b) => t(b).slice(0, 48)),
      primaryChoices: primary.map((b) => b.getAttribute("data-choice")),
      choiceCount: choices.length,
      choices: choices.map((b) => ({ choice: b.getAttribute("data-choice"), label: t(b).slice(0, 48) })),
      technicalExists: Boolean(technical),
      technicalOpen: Boolean(technical && technical.open),
      countdownMatches: (text.match(/Expires in[^.]{0,28}/i) || []).slice(0, 3),
      advisoryCount: (text.match(/advisory/gi) || []).length,
      advisoryText: (text.match(/[^.]{0,80}advisory[^.]{0,80}\./i) || []).slice(0, 2),
      hasApproveCorrection: /Approve correction/i.test(text),
      hasCorrectionRequested: /Correction requested/i.test(text),
      hasApproverLine: /You are an approver, not the creator\./i.test(text),
      hasRecordedZero: /0 recorded/i.test(text),
      hasOneRemaining: /1 remaining/i.test(text),
      rawTokenCounts: tokens,
      consoleRootVisible: vis(q("#consoleRoot")),
    };
  });
}

function diagFor(page) { return page.__diag || {}; }
function attachDiag(page) {
  const diag = { consoleErrors: 0, pageErrors: [], requestFailures: 0, httpErrorCount: 0, httpErrorPaths: [] };
  page.__diag = diag;
  page.on("console", (m) => { if (m.type() === "error") diag.consoleErrors += 1; });
  page.on("pageerror", (e) => diag.pageErrors.push(String(e?.message || e).slice(0, 160)));
  page.on("requestfailed", () => { diag.requestFailures += 1; });
  page.on("response", (r) => {
    if (r.status() >= 400) {
      diag.httpErrorCount += 1;
      try { diag.httpErrorPaths.push(`${r.status()} ${new URL(r.url()).pathname}`); } catch { /* ignore */ }
    }
  });
  return diag;
}

async function shot(page, name) {
  const file = path.join(SCREEN_DIR, name);
  await page.screenshot({ path: file, fullPage: false });
  const st = fs.statSync(file);
  return { name, bytes: st.size, sha256: sha256File(file) };
}

async function loginAndOpen(page, user, password) {
  await page.goto(TARGET_URL, { waitUntil: "domcontentloaded" });
  let signInChooserSeen = false;
  if (new URL(page.url()).pathname.startsWith("/oauth2/sign_in")) {
    signInChooserSeen = true;
    const target = new URL(TARGET_URL);
    const rd = target.pathname + target.search;
    await page.goto(`${BASE.replace(/\/$/, "")}/oauth2/start?rd=${encodeURIComponent(rd)}`, { waitUntil: "domcontentloaded" });
  }
  const userField = page.locator('#username, input[name="username"]').first();
  try {
    await userField.waitFor({ state: "visible", timeout: 45000 });
  } catch (error) {
    let info = { url: safeUrl(page.url()) };
    try {
      info = await page.evaluate(() => ({ url: location.href, title: document.title, text: (document.body?.innerText || "").replace(/\s+/g, " ").slice(0, 900) })).then((x) => ({ ...x, url: safeUrl(x.url) }));
    } catch { /* ignore */ }
    await page.screenshot({ path: path.join(SCREEN_DIR, "_debug-login-failure.png") }).catch(() => {});
    fs.writeFileSync(path.join(EVIDENCE, "login-debug.json"), JSON.stringify({ signInChooserSeen, info, diag: page.__diag || {}, error: String(error?.message || error).slice(0, 500) }, null, 2) + "\n");
    throw new Error(`Keycloak login form not reached: landed=${info.url} title=${info.title || ""} text=${String(info.text || "").slice(0, 220)} diag=${JSON.stringify(page.__diag || {})}`);
  }
  const keycloakHost = new URL(page.url()).hostname;
  if (signInChooserSeen) log("oauth2-proxy sign_in chooser seen -> /oauth2/start -> real Keycloak authorize endpoint");
  await userField.fill(user);
  await page.locator('#password, input[name="password"]').first().fill(password);
  await page.locator('#kc-login, button[type="submit"]').first().click();
  await page.waitForURL((u) => u.hostname === APP_HOST, { timeout: 45000 }).catch(() => {});
  await waitWorkbenchReady(page, { timeout: 25000 }).catch(() => {});
  if (new URL(page.url()).pathname !== "/" || !/task=/.test(page.url())) {
    await page.goto(TARGET_URL, { waitUntil: "domcontentloaded" });
    await waitWorkbenchReady(page, { timeout: 25000 }).catch(() => {});
  }
  // Deep link opens Overview; switch to the Approvals tab by URL, then confirm the default card.
  let opened = false;
  try { opened = await openWorkbenchTab(page, "approvals", { viaUrl: true }); } catch { opened = false; }
  if (!opened) {
    const u = new URL(TARGET_URL); u.searchParams.set("tab", "approvals");
    await page.goto(u.toString(), { waitUntil: "domcontentloaded" });
    await waitWorkbenchReady(page, { timeout: 25000 }).catch(() => {});
  }
  await page.waitForTimeout(900);
  try {
    await page.waitForSelector('#consoleApprovalChoices [data-wb-action="decide"]', { timeout: 20000 });
  } catch (error) {
    const dbg = await page.evaluate(() => ({
      urlPath: location.pathname, search: location.search,
      tabs: [...document.querySelectorAll('[role="tab"][data-tab]')].map((x) => [x.id, x.getAttribute("data-tab"), x.getAttribute("aria-selected")]),
      panels: [...document.querySelectorAll('[role="tabpanel"][data-tab-panel]')].map((x) => [x.getAttribute("data-tab-panel"), x.hidden]),
      choices: document.querySelectorAll("#consoleApprovalChoices").length,
      text: (document.body?.innerText || "").replace(/\s+/g, " ").slice(0, 800),
    })).catch(() => ({}));
    await page.screenshot({ path: path.join(SCREEN_DIR, "_debug-approval-tab-failure.png") }).catch(() => {});
    fs.writeFileSync(path.join(EVIDENCE, "approval-tab-debug.json"), JSON.stringify(dbg, null, 2) + "\n");
    throw new Error(`Approvals default card not shown after tab switch: tabs=${JSON.stringify(dbg.tabs)} panels=${JSON.stringify(dbg.panels)} choices=${dbg.choices} text=${String(dbg.text || "").slice(0, 240)}`);
  }
  await page.waitForTimeout(500);
  return { keycloakHost, afterLoginUrlPath: new URL(page.url()).pathname, signInChooserSeen, approvalsTabOpened: true };
}

async function main() {
  const startedAt = new Date().toISOString();
  const mockFlags = { routeInterception: false, fixedClock: false, fixtureServer: false, injectedData: false, serviceWorkers: "blocked", hostResolverRules: `MAP ${APP_HOST} 127.0.0.1, MAP keycloak 127.0.0.1`, systemProxyBypassed: "--no-proxy-server" };
  const hostResolverArg = `--host-resolver-rules=MAP ${APP_HOST} 127.0.0.1, MAP keycloak 127.0.0.1`;
  log(`Stage 17A A1 browser helper: base=${safeUrl(BASE)} task=${TASK_ID} approval=${APPROVAL_ID}`);
  log(`launch: system Chrome via harness.launchBrowser; ${hostResolverArg}; --no-proxy-server`);
  const { browser, version } = await launchBrowser({ extraArgs: [hostResolverArg, "--no-proxy-server"] });
  log(`browser version: ${version}`);

  const screenshots = [];
  const result = { stage: "17A/A1 CORRECTION", startedAt, browserVersion: version, baseUrl: safeUrl(BASE), taskId: TASK_ID, approvalId: APPROVAL_ID, mockFlags, checks: [], screenshots: [], api: {}, diag: {} };
  let context = null;
  try {
    context = await browser.newContext({
      viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, ignoreHTTPSErrors: true,
      locale: "en-US", timezoneId: "Asia/Shanghai", colorScheme: "light",
      serviceWorkers: "block", acceptDownloads: false,
    });
    const page = await context.newPage();
    page.setDefaultTimeout(25000);
    attachDiag(page);
    const login = await loginAndOpen(page, CAROL_USER, CAROL_PASSWORD);
    result.login = login;
    check("real Keycloak login form reached (host keycloak) for carol", login.keycloakHost === "keycloak", login.keycloakHost);
    check("carol returned to real Caddy edge app (sinan.smoke.test)", login.afterLoginUrlPath === "/", login.afterLoginUrlPath);

    const before = await defaultFacts(page);
    result.before = before;
    screenshots.push(await shot(page, "01-carol-a1-approvals-default-1440x900.png"));
    check("carol sees Stage 8 A1 default approval card", before.primaryCount === 1 && before.choiceCount >= 1, { primaryCount: before.primaryCount, choiceCount: before.choiceCount });
    check("single primary decision action", before.primaryCount === 1, before.primaryLabels);
    check("A1 primary is 'Approve correction' / choice CORRECT", before.hasApproveCorrection && before.primaryChoices.includes("CORRECT"), { labels: before.primaryLabels, choices: before.primaryChoices });
    check("A1 title is 'Correction requested'", before.hasCorrectionRequested, before.titleText);
    check("approver-not-creator line present", before.hasApproverLine, before.bodyText.slice(0, 160));
    check("Technical details present and collapsed by default", before.technicalExists && before.technicalOpen === false, { exists: before.technicalExists, open: before.technicalOpen });
    check("visible countdown present", before.countdownMatches.length > 0, before.countdownMatches);
    check("advisory line present (count 1)", before.advisoryCount === 1, { count: before.advisoryCount, text: before.advisoryText });
    check("default view exposes no raw task/approval/run/cmd/node/rev/epoch/sha tokens", Object.keys(before.rawTokenCounts).length === 0, before.rawTokenCounts);

    const approvalBefore = JSON.parse((await apiGet(page, `/api/v1/approvals/${APPROVAL_ID}`)).text);
    const taskBefore = JSON.parse((await apiGet(page, `/api/v1/tasks/${TASK_ID}`)).text);
    result.approvalBefore = approvalBefore;
    result.taskBefore = taskBefore;
    check("API before: A1 CORRECTION PENDING, required=1, count=0, remaining=1",
      approvalBefore.kind === "CORRECTION" && approvalBefore.state === "PENDING" && approvalBefore.requiredApprovals === 1 && approvalBefore.decisionCount === 0 && approvalBefore.approvalsRemaining === 1,
      { kind: approvalBefore.kind, state: approvalBefore.state, required: approvalBefore.requiredApprovals, count: approvalBefore.decisionCount, remain: approvalBefore.approvalsRemaining });
    check("API before: task phase WAITING_DECISION", taskBefore.phase === "WAITING_DECISION", taskBefore.phase);

    // Click the direct positive primary (Approve correction -> CORRECT).
    await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-positive-choice="true"]').first().click();
    const approvalAfter = await pollApi(page, `/api/v1/approvals/${APPROVAL_ID}`, (d) => d.state === "DECIDED", 25000);
    const taskAfter = await pollApi(page, `/api/v1/tasks/${TASK_ID}`, (d) => d.phase === "CORRECTING", 25000);
    await page.waitForTimeout(900);
    result.approvalAfter = approvalAfter;
    result.taskAfter = taskAfter;
    screenshots.push(await shot(page, "02-carol-after-correct-1440x900.png"));
    check("carol primary click finalizes A1: approval DECIDED, count 1, remaining 0",
      approvalAfter.state === "DECIDED" && approvalAfter.decisionCount === 1 && approvalAfter.approvalsRemaining === 0,
      { state: approvalAfter.state, count: approvalAfter.decisionCount, remain: approvalAfter.approvalsRemaining });
    const decisions = Array.isArray(approvalAfter.decisions) ? approvalAfter.decisions : [];
    check("real CORRECT decision by carol@smoke.test", decisions.some((d) => d.actor === "carol@smoke.test" && d.choice === "CORRECT"), decisions.map((d) => [d.actor, d.choice]));
    check("task phase transitions WAITING_DECISION -> CORRECTING", taskBefore.phase === "WAITING_DECISION" && taskAfter.phase === "CORRECTING", { before: taskBefore.phase, after: taskAfter.phase });
    check("task revision advanced after CORRECT decision", Number(taskAfter.rev) > Number(taskBefore.rev), { beforeRev: taskBefore.rev, afterRev: taskAfter.rev });

    const eventsRes = await apiGet(page, `/api/v1/tasks/${TASK_ID}/events?limit=100`);
    let events = null;
    try { events = JSON.parse(eventsRes.text); } catch { events = null; }
    result.events = events;
    const eventKinds = (events?.items || []).map((e) => e.kind);
    result.eventKinds = eventKinds;
    // Single-approver final A1 emits ApprovalDecided + TaskPhaseChanged (+ CORRECT
    // CommandQueued); ApprovalDecisionRecorded is the quorum-partial event and is
    // absent on this one-approver final path (observed on the real coordinator).
    check("task events include ApprovalDecided + TaskPhaseChanged + CommandQueued",
      ["ApprovalDecided", "TaskPhaseChanged", "CommandQueued"].every((k) => eventKinds.includes(k)), eventKinds);
    result.diag.carol = diagFor(page);
    check("browser diagnostics clean (no console errors/page errors/failed requests/http>=400)",
      result.diag.carol.consoleErrors === 0 && result.diag.carol.pageErrors.length === 0 && result.diag.carol.requestFailures === 0 && result.diag.carol.httpErrorCount === 0,
      result.diag.carol);
    await context.close(); context = null;
  } finally {
    if (context) await context.close().catch(() => {});
    await browser.close().catch(() => {});
  }

  for (const [rel, res] of Object.entries(API)) {
    let body = res.text;
    try { body = JSON.stringify(JSON.parse(res.text), null, 2); } catch { /* keep text */ }
    const name = rel.replace(/^\/api\/v1\//, "").replace(/[^A-Za-z0-9_.-]+/g, "_");
    fs.writeFileSync(path.join(API_DIR, `${name}.json`), body + "\n");
  }

  result.finishedAt = new Date().toISOString();
  result.screenshots = screenshots;
  check("screenshots captured (2 key PNGs, non-empty)", screenshots.length === 2 && screenshots.every((s) => s.bytes > 5000), screenshots.map((s) => [s.name, s.bytes]));
  for (const s of screenshots) fs.writeFileSync(path.join(SCREEN_DIR, `${s.name}.sha256`), s.sha256 + "\n");
  result.checks = checks;
  result.summary = { total: checks.length, passed: checks.filter((c) => c.ok).length, failed: checks.filter((c) => !c.ok).length };
  fs.writeFileSync(path.join(EVIDENCE, "checks.json"), JSON.stringify(result, null, 2) + "\n");
  fs.writeFileSync(path.join(EVIDENCE, "live-browser.log"), logLines.join("\n") + "\n");
  const failed = checks.filter((c) => !c.ok);
  log(`summary: ${result.summary.passed}/${result.summary.total} passed`);
  if (failed.length) {
    console.error("Stage 17A A1 browser checks failed: " + failed.map((c) => c.name).join("; "));
    process.exitCode = 1;
  }
}

main().catch((error) => {
  try {
    fs.mkdirSync(EVIDENCE, { recursive: true });
    fs.writeFileSync(path.join(EVIDENCE, "live-browser-error.txt"), String(error?.stack || error) + "\n");
    fs.writeFileSync(path.join(EVIDENCE, "checks.json"), JSON.stringify({ error: String(error?.message || error), checks, log: logLines }, null, 2) + "\n");
  } catch { /* best effort */ }
  console.error("Stage 17A A1 browser helper error: " + (error?.message || error));
  process.exit(1);
});
