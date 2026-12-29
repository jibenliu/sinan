#!/usr/bin/env node
/*
 * Stage 8R live OIDC browser E2E helper (task-205).
 *
 * REAL path only: system Chrome (Playwright) -> Keycloak 26 login form (real
 * authorization-code flow) -> oauth2-proxy -> Caddy -> real web/coordinator on
 * the isolated run_oidc_smoke.sh --idp keycloak stack. No page.route(), no
 * fixed clock, no fixture server, no injected data.
 *
 * It logs in as carol (P9 + role:P9:approver via real Keycloak groups), opens
 * the Stage 8 default Approvals view for a FINAL approval (dual-approval,
 * requiredApprovals=2), records facts + screenshot, clicks the direct primary
 * "Accept result"; then logs in as grace (P9 + role:approver) in a new browser
 * context and completes the quorum -> task DONE. Captures screenshots + API
 * JSON + checks. Passwords come from env; never printed or written.
 *
 * The isolated stack's public URL and Keycloak issuer use test hostnames
 * (sinan.smoke.test, keycloak). Chrome is launched with --host-resolver-rules
 * mapping those names to 127.0.0.1 so the browser reaches the real Caddy
 * (published via a temp TCP relay on 443) and Keycloak (relay on 8080). This is
 * DNS mapping for the throwaway test hostnames, not request interception or a
 * route mock; TLS is the self-signed test cert (ignoreHTTPSErrors only).
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { launchBrowser, sleep } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const BASE = requiredEnv("STAGE8R_BASE_URL");
const TASK_ID = requiredEnv("STAGE8R_TASK_ID");
const APPROVAL_ID = requiredEnv("STAGE8R_APPROVAL_ID");
const EVIDENCE = requiredEnv("STAGE8R_EVIDENCE_DIR");
const CAROL_USER = process.env.STAGE8R_CAROL_USER || "carol";
const CAROL_PASSWORD = requiredEnv("STAGE8R_CAROL_PASSWORD");
const GRACE_USER = process.env.STAGE8R_GRACE_USER || "grace";
const GRACE_PASSWORD = requiredEnv("STAGE8R_GRACE_PASSWORD");

function requiredEnv(name) {
  const value = process.env[name];
  if (!value) throw new Error(`missing env ${name}`);
  return value;
}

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
function safeUrl(u) {
  try { const x = new URL(u); return x.origin + x.pathname; } catch { return "invalid"; }
}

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
      bodyText: text.slice(0, 1500),
      primaryCount: primary.length,
      primaryLabels: primary.map((b) => t(b).slice(0, 48)),
      choiceCount: choices.length,
      choices: choices.map((b) => ({ choice: b.getAttribute("data-choice"), label: t(b).slice(0, 48) })),
      technicalExists: Boolean(technical),
      technicalOpen: Boolean(technical && technical.open),
      countdownMatches: (text.match(/Expires in[^.]{0,28}/i) || []).slice(0, 3),
      advisoryCount: (text.match(/advisory/gi) || []).length,
      advisoryText: (text.match(/[^.]{0,80}advisory[^.]{0,80}\./i) || []).slice(0, 2),
      hasAcceptResult: /Accept result/i.test(text),
      hasRecordedZero: /0 recorded/i.test(text),
      hasRecordedOne: /1 recorded/i.test(text),
      hasTwoRemaining: /2 remaining/i.test(text),
      hasOneRemaining: /1 remaining/i.test(text),
      rawTokenCounts: tokens,
      consoleRootVisible: vis(q("#consoleRoot")),
    };
  });
}

function diagFor(page) {
  return page.__diag || {};
}

async function loginAndOpen(page, user, password) {
  await page.goto(TARGET_URL, { waitUntil: "domcontentloaded" });
  // oauth2-proxy shows its real provider chooser at /oauth2/sign_in for a bare
  // unauthenticated navigation; select the single provider exactly as a user
  // would (or go to the same /oauth2/start the scripted browser uses).
  let signInChooserSeen = false;
  if (new URL(page.url()).pathname.startsWith("/oauth2/sign_in")) {
    signInChooserSeen = true;
    const target = new URL(TARGET_URL);
    const rd = target.pathname + target.search;
    await page.goto(`${BASE.replace(/\/$/, "")}/oauth2/start?rd=${encodeURIComponent(rd)}`, { waitUntil: "domcontentloaded" });
  }
  // Real Keycloak login form (authorization-code flow). No route interception.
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
  // Deep link opens Overview; switch to the Approvals tab by URL (?tab=approvals),
  // as a user clicking the Approvals tab would. Then confirm the default card.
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

async function main() {
  const startedAt = new Date().toISOString();
  const mockFlags = { routeInterception: false, fixedClock: false, fixtureServer: false, injectedData: false, serviceWorkers: "blocked", hostResolverRules: `MAP ${APP_HOST} 127.0.0.1, MAP keycloak 127.0.0.1`, systemProxyBypassed: "--no-proxy-server" };
  const hostResolverArg = `--host-resolver-rules=MAP ${APP_HOST} 127.0.0.1, MAP keycloak 127.0.0.1`;
  log(`REAL browser helper: base=${safeUrl(BASE)} task=${TASK_ID} approval=${APPROVAL_ID}`);
  log(`launch: system Chrome via harness.launchBrowser; ${hostResolverArg}; --no-proxy-server (system HTTP proxy 127.0.0.1:7897 would otherwise intercept test hostnames)`);
  const { browser, version } = await launchBrowser({ extraArgs: [hostResolverArg, "--no-proxy-server"] });
  log(`browser version: ${version}`);

  const screenshots = [];
  const result = { startedAt, browserVersion: version, baseUrl: safeUrl(BASE), taskId: TASK_ID, approvalId: APPROVAL_ID, mockFlags, checks: [], screenshots: [], api: {}, diag: {} };
  let carolContext = null;
  let graceContext = null;
  try {
    // ---------- carol: real Keycloak login + Stage 8 default approvals view ----------
    carolContext = await browser.newContext({
      viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, ignoreHTTPSErrors: true,
      locale: "en-US", timezoneId: "Asia/Shanghai", colorScheme: "light",
      serviceWorkers: "block", acceptDownloads: false,
    });
    const carolPage = await carolContext.newPage();
    carolPage.setDefaultTimeout(25000);
    attachDiag(carolPage);
    const carolLogin = await loginAndOpen(carolPage, CAROL_USER, CAROL_PASSWORD);
    result.carolLogin = carolLogin;
    check("real Keycloak login form reached (host keycloak) for carol", carolLogin.keycloakHost === "keycloak", carolLogin.keycloakHost);
    check("carol returned to real Caddy edge app (sinan.smoke.test)", carolLogin.afterLoginUrlPath === "/", carolLogin.afterLoginUrlPath);

    const before = await defaultFacts(carolPage);
    result.carolBefore = before;
    screenshots.push(await shot(carolPage, "01-carol-approvals-default-1440x900.png"));
    check("carol sees Stage 8 default approvals card (choices visible)", before.primaryCount === 1 && before.choiceCount >= 1, { primaryCount: before.primaryCount, choiceCount: before.choiceCount });
    check("single primary decision action", before.primaryCount === 1, before.primaryLabels);
    check("FINAL primary is Accept result", before.hasAcceptResult && before.primaryLabels.some((x) => /accept/i.test(x)), before.primaryLabels);
    check("Technical details present and collapsed by default", before.technicalExists && before.technicalOpen === false, { exists: before.technicalExists, open: before.technicalOpen });
    check("visible countdown present", before.countdownMatches.length > 0, before.countdownMatches);
    check("advisory line present (≤1 semantic)", before.advisoryCount === 1, { count: before.advisoryCount, text: before.advisoryText });
    check("default view exposes no raw task/approval/run/cmd/node/rev/epoch/sha tokens", Object.keys(before.rawTokenCounts).length === 0, before.rawTokenCounts);
    check("quorum progress shown 0 recorded / 2 remaining", before.hasRecordedZero && before.hasTwoRemaining, before.bodyText.slice(0, 200));

    const carolApprovalBefore = JSON.parse((await apiGet(carolPage, `/api/v1/approvals/${APPROVAL_ID}`)).text);
    result.api.carolApprovalBefore = carolApprovalBefore;
    check("API before carol: FINAL PENDING count 0 remain 2", carolApprovalBefore.state === "PENDING" && carolApprovalBefore.decisionCount === 0 && carolApprovalBefore.approvalsRemaining === 2, { state: carolApprovalBefore.state, count: carolApprovalBefore.decisionCount, remain: carolApprovalBefore.approvalsRemaining });

    // Click the direct positive primary (ACCEPT); no confirmation dialog for FINAL positive.
    await carolPage.locator('#consoleApprovalChoices [data-wb-action="decide"][data-positive-choice="true"]').first().click();
    const carolAfter = await pollApi(carolPage, `/api/v1/approvals/${APPROVAL_ID}`, (d) => d.decisionCount >= 1, 20000);
    await carolPage.waitForTimeout(900);
    result.carolApprovalAfter = carolAfter;
    result.api.carolApprovalAfter = API[`/api/v1/approvals/${APPROVAL_ID}`];
    screenshots.push(await shot(carolPage, "02-carol-after-partial-1440x900.png"));
    check("carol primary click recorded real ACCEPT decision (count 1, remain 1, PENDING)",
      carolAfter.decisionCount === 1 && carolAfter.approvalsRemaining === 1 && carolAfter.state === "PENDING",
      { state: carolAfter.state, count: carolAfter.decisionCount, remain: carolAfter.approvalsRemaining });
    const carolDecisions = Array.isArray(carolAfter.decisions) ? carolAfter.decisions : [];
    check("carol decision actor/choice = carol@smoke.test / ACCEPT",
      carolDecisions.some((d) => d.actor === "carol@smoke.test" && d.choice === "ACCEPT"),
      carolDecisions.map((d) => [d.actor, d.choice]));
    const carolTask = JSON.parse((await apiGet(carolPage, `/api/v1/tasks/${TASK_ID}`)).text);
    result.carolTaskAfter = carolTask;
    check("task remains AWAITING_ACCEPTANCE after carol partial (not DONE)", carolTask.phase === "AWAITING_ACCEPTANCE", carolTask.phase);
    result.diag.carol = diagFor(carolPage);
    await carolContext.close(); carolContext = null;

    // ---------- grace: new real OIDC login; complete quorum -> DONE ----------
    graceContext = await browser.newContext({
      viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1, ignoreHTTPSErrors: true,
      locale: "en-US", timezoneId: "Asia/Shanghai", colorScheme: "light",
      serviceWorkers: "block", acceptDownloads: false,
    });
    const gracePage = await graceContext.newPage();
    gracePage.setDefaultTimeout(25000);
    attachDiag(gracePage);
    const graceLogin = await loginAndOpen(gracePage, GRACE_USER, GRACE_PASSWORD);
    result.graceLogin = graceLogin;
    check("real Keycloak login reachable for grace (second distinct identity)", graceLogin.keycloakHost === "keycloak", graceLogin.keycloakHost);
    const graceBefore = await defaultFacts(gracePage);
    result.graceBefore = graceBefore;
    screenshots.push(await shot(gracePage, "03-grace-approvals-default-1of2-1440x900.png"));
    check("grace sees default approvals card at 1 recorded / 1 remaining", graceBefore.primaryCount === 1 && graceBefore.hasRecordedOne && graceBefore.hasOneRemaining, { primary: graceBefore.primaryCount, recordedOne: graceBefore.hasRecordedOne, oneRemaining: graceBefore.hasOneRemaining });
    check("grace default view also hides raw tokens and Technical details collapsed", Object.keys(graceBefore.rawTokenCounts).length === 0 && graceBefore.technicalOpen === false, { tokens: graceBefore.rawTokenCounts, technicalOpen: graceBefore.technicalOpen });

    const graceApprovalBefore = JSON.parse((await apiGet(gracePage, `/api/v1/approvals/${APPROVAL_ID}`)).text);
    result.graceApprovalBefore = graceApprovalBefore;
    check("API before grace: PENDING count 1 remain 1", graceApprovalBefore.state === "PENDING" && graceApprovalBefore.decisionCount === 1 && graceApprovalBefore.approvalsRemaining === 1, { state: graceApprovalBefore.state, count: graceApprovalBefore.decisionCount, remain: graceApprovalBefore.approvalsRemaining });

    await gracePage.locator('#consoleApprovalChoices [data-wb-action="decide"][data-positive-choice="true"]').first().click();
    const graceAfter = await pollApi(gracePage, `/api/v1/approvals/${APPROVAL_ID}`, (d) => d.state === "DECIDED", 25000);
    const graceTask = await pollApi(gracePage, `/api/v1/tasks/${TASK_ID}`, (d) => d.phase === "DONE", 25000);
    await gracePage.waitForTimeout(900);
    result.graceApprovalAfter = graceAfter;
    result.graceTaskAfter = graceTask;
    result.api.graceApprovalAfter = API[`/api/v1/approvals/${APPROVAL_ID}`];
    screenshots.push(await shot(gracePage, "04-grace-after-final-done-1440x900.png"));
    check("grace primary click finalizes quorum: approval DECIDED count 2 remain 0", graceAfter.state === "DECIDED" && graceAfter.decisionCount === 2 && graceAfter.approvalsRemaining === 0, { state: graceAfter.state, count: graceAfter.decisionCount, remain: graceAfter.approvalsRemaining });
    const graceDecisions = Array.isArray(graceAfter.decisions) ? graceAfter.decisions : [];
    check("decisions list has two distinct approvers carol + grace ACCEPT",
      graceDecisions.some((d) => d.actor === "carol@smoke.test" && d.choice === "ACCEPT") &&
      graceDecisions.some((d) => d.actor === "grace@smoke.test" && d.choice === "ACCEPT"),
      graceDecisions.map((d) => [d.actor, d.choice]));
    check("task reached DONE via real browser decisions", graceTask.phase === "DONE", graceTask.phase);

    // extra audit/evidence reads (same browser session, read-only)
    const events = await apiGet(gracePage, `/api/v1/tasks/${TASK_ID}/events?limit=100`);
    const manifests = await apiGet(gracePage, `/api/v1/tasks/${TASK_ID}/context-manifests?limit=100`);
    result.api.taskEventsStatus = events.status; result.api.contextManifestsStatus = manifests.status;
    result.diag.grace = diagFor(gracePage);
    await graceContext.close(); graceContext = null;
  } finally {
    if (carolContext) await carolContext.close().catch(() => {});
    if (graceContext) await graceContext.close().catch(() => {});
    await browser.close().catch(() => {});
  }

  // persist API bodies (sanitized of nothing secret; API has no credentials/cookies)
  for (const [rel, res] of Object.entries(API)) {
    let body = res.text;
    try { body = JSON.stringify(JSON.parse(res.text), null, 2); } catch { /* keep text */ }
    const name = rel.replace(/^\/api\/v1\//, "").replace(/[^A-Za-z0-9_.-]+/g, "_");
    fs.writeFileSync(path.join(API_DIR, `${name}.json`), body + "\n");
  }

  result.finishedAt = new Date().toISOString();
  result.screenshots = screenshots;
  check("screenshots captured (4 key PNGs, non-empty)", screenshots.length === 4 && screenshots.every((s) => s.bytes > 5000), screenshots.map((s) => [s.name, s.bytes]));
  for (const s of screenshots) fs.writeFileSync(path.join(SCREEN_DIR, `${s.name}.sha256`), s.sha256 + "\n");
  result.checks = checks;
  result.summary = { total: checks.length, passed: checks.filter((c) => c.ok).length, failed: checks.filter((c) => !c.ok).length };
  fs.writeFileSync(path.join(EVIDENCE, "checks.json"), JSON.stringify(result, null, 2) + "\n");
  fs.writeFileSync(path.join(EVIDENCE, "live-browser.log"), logLines.join("\n") + "\n");
  const failed = checks.filter((c) => !c.ok);
  log(`summary: ${result.summary.passed}/${result.summary.total} passed`);
  if (failed.length) {
    console.error("Stage 8R browser checks failed: " + failed.map((c) => c.name).join("; "));
    process.exitCode = 1;
  }
}

main().catch((error) => {
  try {
    fs.mkdirSync(EVIDENCE, { recursive: true });
    fs.writeFileSync(path.join(EVIDENCE, "live-browser-error.txt"), String(error?.stack || error) + "\n");
    fs.writeFileSync(path.join(EVIDENCE, "checks.json"), JSON.stringify({ error: String(error?.message || error), checks, log: logLines }, null, 2) + "\n");
  } catch { /* best effort */ }
  console.error("Stage 8R browser helper error: " + (error?.message || error));
  process.exit(1);
});
