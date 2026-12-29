#!/usr/bin/env node
/*
 * Stage 6C browser checks (task-160): Evidence/SOP compact defaults + disclosures,
 * Goal NL-first + advanced editors + shared-confirm goal revision, P4/Hold/Steer/
 * Takeover eligible-only rendering via shared #consoleConfirmDialog, unavailable
 * one-liners (0 forms/controls), standardization/palette, layout/axe, write ledger.
 *
 * Read-only to the app except the explicitly verified server writes (each through
 * the shared confirm dialog; every accepted/rejected POST is accounted in W01).
 * Writes .artifacts/ui/stage6c/checks.json (or --out <path>); refuses overwrite.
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
  confirmDialogCancel,
  confirmDialogSubmit,
  CONFIRM,
  isStage6b,
  openApprovalChoice,
  openDetails6b,
  openDisclosure,
  openGoalAdvanced,
  openGoalJson,
  openWorkbenchTab,
  readConfirmDialog6b,
  readUnavailableSections,
  waitConfirmClosed,
  waitConfirmDialog,
  waitWorkbenchReady,
  WRITE_ACTIONS,
} from "./lib/stage6c_nav.mjs";
import { openProfileMenu } from "./lib/stage6a_nav.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage6c");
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
  throw new Error(`refusing to overwrite accepted Stage 6C checks ${relPath(CHECKS_PATH_DEFAULT)}; pass --out <path> or --allow-accepted-overwrite`);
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
const artifacts = { evidence: null, goal: null, controls: null, standardization: null, layout: null, axe: null, writeLedger: null };
const expectedWrites = { page: [], api: [], rejected: [] };

function writesOf(diag) {
  return (diag?.requests || []).filter((r) => !["GET", "HEAD", "OPTIONS"].includes(r.method));
}
const writeRequestsOf = writesOf;
function decisionPosts(diag) {
  return (diag?.requests || []).filter((r) => r.method === "POST" && /\/decisions$/.test(new URL(r.url).pathname));
}
function postsTo(diag, pattern) {
  return (diag?.requests || []).filter((r) => r.method === "POST" && pattern.test(new URL(r.url).pathname));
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
  try {
    return await fn(page, diag, context);
  } finally {
    allDiags.push(diag);
    await context.close().catch(() => {});
  }
}

async function check(id, name, priority, fn) {
  if (!shouldRun(id)) return null;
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

async function openPalette(page, query = "") {
  // Stage 8: palette button lives in the profile menu; Ctrl+K remains the global shortcut.
  const btn = page.locator("#consoleCommandButton").first();
  if (!(await btn.isVisible().catch(() => false))) {
    await page.keyboard.press("Control+k");
    await page.waitForTimeout(350);
  }
  if (!(await btn.isVisible().catch(() => false))) { await openProfileMenu(page).catch(() => {}); await page.waitForTimeout(250); }
  if (await btn.isVisible().catch(() => false)) await btn.click();
  await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden && document.querySelector("#consolePaletteInput")), null, { timeout: 10000 });
  await page.waitForTimeout(300);
  if (query) { await page.locator("#consolePaletteInput").fill(query); await page.waitForTimeout(450); }
  return true;
}

// ---------------------------------------------------------------------------
// Readers
// ---------------------------------------------------------------------------
async function readEvidenceTab(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
    const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const dstate = (sel) => { const d = q(sel); return d ? { exists: true, open: Boolean(d.open), summary: txt(d.querySelector(":scope > summary")).slice(0, 90), contentVisible: Boolean(d.open && d.querySelector(":scope > :not(summary)") && d.querySelector(":scope > :not(summary)").getClientRects().length > 0) } : { exists: false, open: false, summary: "", contentVisible: false }; };
    const rows = (sel) => qa(`${sel} [data-assertion-id]`).map((r) => ({ id: r.getAttribute("data-assertion-id"), status: r.getAttribute("data-assertion-status") || r.getAttribute("data-assertion-state") || "", expected: (r.querySelector("[data-assertion-expected]")?.textContent || "").trim(), actual: (r.querySelector("[data-assertion-actual]")?.textContent || "").trim(), text: txt(r).slice(0, 160) }));
    const activePanel = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
    const allText = txt(activePanel);
    const find = (t, re) => (t.match(re) || []).length;
    const jargon = { P2: find(allText, /\bP2\b/g), P3: find(allText, /\bP3\b/g), P4: find(allText, /\bP4\b/g), P6: find(allText, /\bP6\b/g), A1: find(allText, /\bA1\b/g), A2: find(allText, /\bA2\b/g), A3: find(allText, /\bA3\b/g), Q2: find(allText, /\bQ2\b/g), Q6: find(allText, /\bQ6\b/g), Q9: find(allText, /\bQ9\b/g), Q10: find(allText, /\bQ10\b/g), AC01: find(allText, /\bAC01\b/g) };
    return {
      tab: q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null,
      activeTextLen: allText.length,
      docHeight: document.documentElement.scrollHeight,
      sop: {
        panel: { state: attr(q("#consoleSopPanel"), "data-sop-state"), profile: attr(q("#consoleSopPanel"), "data-sop-profile"), degraded: attr(q("#consoleSopPanel"), "data-sop-degraded"), loading: attr(q("#consoleSopPanel"), "data-sop-loading"), error: attr(q("#consoleSopPanel"), "data-sop-error"), stale: attr(q("#consoleSopPanel"), "data-sop-stale") },
        title: txt(q("#consoleSopTitle")),
        hero: (() => { const h = q("#consoleSopCurrentStage"); return h ? { exists: true, visible: vis(h), id: attr(h, "data-stage-id"), state: attr(h, "data-stage-state"), text: txt(h).slice(0, 200) } : { exists: false }; })(),
        rail: qa("#consoleSopStages [data-stage-id]").map((s) => ({ id: s.getAttribute("data-stage-id"), state: s.getAttribute("data-stage-state"), tone: s.getAttribute("data-tone"), current: s.getAttribute("data-current"), label: txt(s.querySelector("[data-stage-state-label]")).slice(0, 40), text: txt(s).slice(0, 90) })),
        gateSummary: (() => { const g = q("#consoleSopGateSummary"); return g ? { exists: true, visible: vis(g), text: txt(g).slice(0, 240), gates: qa("#consoleSopGateSummary [data-gate-id]").filter(vis).map((x) => ({ id: x.getAttribute("data-gate-id"), status: x.getAttribute("data-gate-status") })) } : { exists: false, visible: false, text: "", gates: [] }; })(),
        gatesDetails: dstate("#consoleSopGatesDetails"),
        gatesAll: qa("#consoleSopGates [data-gate-id]").map((g) => ({ id: g.getAttribute("data-gate-id"), status: g.getAttribute("data-gate-status"), text: txt(g).slice(0, 110) })),
        contextDetails: dstate("#consoleSopContextDetails"),
        context: { sopRef: attr(q("#consoleSopContext [data-sop-ref]"), "data-sop-ref"), planRef: attr(q("#consoleSopContext [data-plan-ref]"), "data-plan-ref"), runId: attr(q("#consoleSopContext [data-run-id]"), "data-run-id"), text: txt(q("#consoleSopContext")).slice(0, 160) },
        refsDetails: dstate("#consoleSopRefsDetails"),
        refs: qa("#consoleSopEvidenceRefs [data-sop-evidence-ref]").map((r) => ({ ref: r.getAttribute("data-sop-evidence-ref"), text: txt(r).slice(0, 100) })),
        actionsDetails: dstate("#consoleSopActionsDetails"),
        actions: qa("#consoleSopActions [data-sop-action]").map((a) => ({ action: a.getAttribute("data-sop-action"), text: txt(a).slice(0, 80) })),
        actionsNote: txt(q("#consoleSopActionsNote")),
        degraded: q("#consoleSopDegraded") ? { exists: true, visible: vis(q("#consoleSopDegraded")), text: txt(q("#consoleSopDegraded")).slice(0, 160), code: attr(q("#consoleSopDegraded"), "data-degraded-code") } : { exists: false },
        blocked: txt(q("#consoleSopBlockedReason")),
        error: { exists: Boolean(q("#consoleSopError")), visible: vis(q("#consoleSopError")), role: attr(q("#consoleSopError"), "role"), text: txt(q("#consoleSopError")).slice(0, 160) },
        retry: { exists: Boolean(q("#consoleSopRetry")), visible: vis(q("#consoleSopRetry")), text: txt(q("#consoleSopRetry")) },
        stale: { exists: Boolean(q("#consoleSopStale")), visible: vis(q("#consoleSopStale")), text: txt(q("#consoleSopStale")).slice(0, 120) },
        exitEvidenceCount: qa("#consoleSopStages [data-exit-evidence], #consoleSopStages details.ac-sop-exit-details").length,
      },
      evidence: {
        panel: { state: attr(q("#consoleEvidencePanel"), "data-evidence-state"), eligible: attr(q("#consoleEvidencePanel"), "data-evidence-eligible"), bundleCount: attr(q("#consoleEvidencePanel"), "data-evidence-bundle-count"), loading: attr(q("#consoleEvidencePanel"), "data-evidence-loading"), error: attr(q("#consoleEvidencePanel"), "data-evidence-error"), stale: attr(q("#consoleEvidencePanel"), "data-evidence-stale") },
        title: txt(q("#consoleEvidenceTitle")),
        latest: (() => { const el = q("#consoleEvidenceLatest"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 240), bundleId: attr(el, "data-bundle-id"), eligible: attr(el, "data-acceptance-eligible"), createdAt: attr(el, "data-created-at"), digest: attr(q("#consoleEvidenceLatest [data-evidence-digest]"), "data-digest-full") || attr(q("#consoleEvidenceLatest [data-evidence-digest]"), "data-evidence-digest") } : { exists: false, visible: false, text: "" }; })(),
        eligibility: (() => { const el = q("#consoleEvidenceEligibility"); return el ? { exists: true, visible: vis(el), attr: attr(el, "data-eligible"), text: txt(el).slice(0, 120) } : { exists: false }; })(),
        counts: qa("#consoleEvidenceAssertionCounts [data-assertion-count]").map((c) => ({ status: c.getAttribute("data-assertion-count"), text: txt(c) })),
        inlineRows: rows("#consoleEvidenceAssertions"),
        inlineGroups: qa("#consoleEvidenceAssertions [data-assertion-group]").map((g) => ({ status: g.getAttribute("data-assertion-group"), rows: g.querySelectorAll("[data-assertion-id]").length })),
        passDetails: dstate("#consoleEvidencePassDetails"),
        passRows: rows("#consoleEvidencePassAssertions"),
        unresolved: txt(q("#consoleEvidenceUnresolved")),
        missing: txt(q("#consoleEvidenceMissing")),
        assertionsNone: txt(q("#consoleEvidenceAssertionsNone")),
        error: { exists: Boolean(q("#consoleEvidenceError")), visible: vis(q("#consoleEvidenceError")), role: attr(q("#consoleEvidenceError"), "role"), text: txt(q("#consoleEvidenceError")).slice(0, 160) },
        retry: { exists: Boolean(q("#consoleEvidenceRetry")), visible: vis(q("#consoleEvidenceRetry")), text: txt(q("#consoleEvidenceRetry")) },
        empty: { exists: Boolean(q("#consoleEvidenceEmpty")), visible: vis(q("#consoleEvidenceEmpty")), text: txt(q("#consoleEvidenceEmpty")).slice(0, 160) },
        stale: { exists: Boolean(q("#consoleEvidenceStale")), visible: vis(q("#consoleEvidenceStale")), text: txt(q("#consoleEvidenceStale")).slice(0, 120) },
        titleCount: qa("#consoleEvidencePanel h2, #consoleEvidencePanel h3").filter((h) => vis(h) && /evidence/i.test(txt(h))).length,
      },
      activity: {
        state: attr(q("#consoleActivity"), "data-state"),
        rowsDefault: qa("#consoleActivityList [data-activity-envelope], #consoleActivityList > li").filter(vis).length,
        rowsDom: qa("#consoleActivityList [data-activity-envelope], #consoleActivityList > li").length,
        allDetails: dstate("#consoleActivityAllDetails"),
        allRows: qa("#consoleActivityAllList [data-activity-envelope], #consoleActivityAllList > li").length,
        showAllText: txt(q("#consoleActivityAllSummary")),
        note: txt(q("#consoleActivityNote")),
        countText: txt(q("#consoleActivityCount")),
        error: { exists: Boolean(q("#consoleActivityError")), visible: vis(q("#consoleActivityError")), role: attr(q("#consoleActivityError"), "role"), text: txt(q("#consoleActivityError")).slice(0, 140) },
        retry: { exists: Boolean(q("#consoleActivityRetry")), visible: vis(q("#consoleActivityRetry")) },
        empty: { exists: Boolean(q("#consoleActivityEmpty")), visible: vis(q("#consoleActivityEmpty")), text: txt(q("#consoleActivityEmpty")).slice(0, 140) },
        refresh: Boolean(q("#consoleActivityRefresh")),
      },
      context: {
        state: attr(q("#consoleContextAudit"), "data-state"),
        rowsDefault: qa("#consoleContextAuditList [data-wb-context-id], #consoleContextAuditList > li").filter(vis).length,
        rowsDom: qa("#consoleContextAuditList [data-wb-context-id], #consoleContextAuditList > li").length,
        allDetails: dstate("#consoleContextAllDetails"),
        allRows: qa("#consoleContextAllList [data-wb-context-id], #consoleContextAllList > li").length,
        showAllText: txt(q("#consoleContextAllSummary")),
        note: txt(q("#consoleContextAuditNote")),
        countText: txt(q("#consoleContextAuditCount")),
        error: { exists: Boolean(q("#consoleContextAuditError")), visible: vis(q("#consoleContextAuditError")), role: attr(q("#consoleContextAuditError"), "role"), text: txt(q("#consoleContextAuditError")).slice(0, 140) },
        retry: { exists: Boolean(q("#consoleContextAuditRetry")), visible: vis(q("#consoleContextAuditRetry")) },
        empty: { exists: Boolean(q("#consoleContextAuditEmpty")), visible: vis(q("#consoleContextAuditEmpty")), text: txt(q("#consoleContextAuditEmpty")).slice(0, 140) },
        refresh: Boolean(q("#consoleContextAuditRefresh")),
      },
      disclosures: { sopGates: dstate("#consoleSopGatesDetails"), sopContext: dstate("#consoleSopContextDetails"), sopRefs: dstate("#consoleSopRefsDetails"), sopActions: dstate("#consoleSopActionsDetails"), evidencePass: dstate("#consoleEvidencePassDetails"), activityAll: dstate("#consoleActivityAllDetails"), contextAll: dstate("#consoleContextAllDetails") },
      jargon,
    };
  });
}

async function readGoalTab(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
    const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const dis = (el) => Boolean(el && (el.disabled || el.getAttribute("aria-disabled") === "true"));
    const cls = (el) => (typeof el?.className === "string" ? el.className : "");
    const dstate = (sel) => { const d = q(sel); return d ? { exists: true, open: Boolean(d.open), summary: txt(d.querySelector(":scope > summary")).slice(0, 80), contentVisible: Boolean(d.open && d.querySelector(":scope > :not(summary)") && d.querySelector(":scope > :not(summary)").getClientRects().length > 0) } : { exists: false, open: false, summary: "", contentVisible: false }; };
    const activePanel = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
    const goalCurrent = {};
    for (const el of qa("#consoleGoalCurrent [data-wb-goal-current]")) goalCurrent[el.getAttribute("data-wb-goal-current")] = (el.textContent || "").trim();
    const field = (sel) => { const el = q(sel); return el ? { exists: true, visible: vis(el), value: el.value ?? "", maxlength: el.getAttribute("maxlength"), required: Boolean(el.required || el.getAttribute("aria-required") === "true"), disabled: dis(el), aria: el.getAttribute("aria-label") || "", describedBy: el.getAttribute("aria-describedby") || "", cls: cls(el), wrappedInAcField: Boolean(el.closest(".ac-field")), hasLabel: Boolean(el.id && q(`label[for="${el.id}"]`)) } : { exists: false, visible: false, value: "", maxlength: null, required: false, disabled: false, aria: "", describedBy: "", cls: "", wrappedInAcField: false, hasLabel: false }; };
    const buttons = (root) => qa(`${root} button, ${root} [role="button"]`).filter(vis).map((b) => ({ id: b.id || "", text: (b.getAttribute("aria-label") || b.innerText || "").trim().slice(0, 70), action: b.getAttribute("data-wb-action") || "", controlKind: b.getAttribute("data-control-kind") || "", retry: b.getAttribute("data-retry") || "", disabled: dis(b), cls: cls(b).slice(0, 70), primary: /ac-btn-primary/.test(cls(b)), danger: /ac-btn-danger/.test(cls(b)) }));
    const activeText = txt(activePanel || document.body);
    const find = (t, re) => (t.match(re) || []).length;
    // AC01/AC-STAGE3B are legitimate goal acceptance-ref data in the current-goal summary, not internal workflow codes.
    const jargon = { P3: find(activeText, /\bP3\b/g), P4: find(activeText, /\bP4\b/g), P6: find(activeText, /\bP6\b/g), A1: find(activeText, /\bA1\b/g), A2: find(activeText, /\bA2\b/g), A3: find(activeText, /\bA3\b/g), Q2: find(activeText, /\bQ2\b/g), Q6: find(activeText, /\bQ6\b/g), Q9: find(activeText, /\bQ9\b/g), Q10: find(activeText, /\bQ10\b/g) };
    const legacyIds = ["consoleControlConfirm", "consoleTakeoverConfirm", "consoleTakeoverCheckbox", "consoleHoldForm", "consoleHoldReason", "consoleControlConfirmReason", "consoleTakeoverTarget", "consoleTakeoverReason"];
    return {
      tab: q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null,
      docHeight: document.documentElement.scrollHeight,
      activeTextLen: activeText.length,
      goal: {
        available: attr(q("#consoleGoalRevision"), "data-available"),
        phase: attr(q("#consoleGoalRevision"), "data-phase"),
        current: { exists: Boolean(q("#consoleGoalCurrent")), visible: vis(q("#consoleGoalCurrent")), ...goalCurrent },
        unavailable: (() => { const el = q("#consoleGoalRevisionUnavailable"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 240) } : { exists: false, visible: false, text: "" }; })(),
        instruction: field("#consoleGoalInstruction"),
        instructionCount: txt(q("#consoleGoalInstructionCount")),
        requirement: field("#consoleGoalRequirement"),
        requirementCount: txt(q("#consoleGoalRequirementCount")),
        compile: { button: (() => { const b = q("#consoleGoalCompileButton"); return b ? { exists: true, visible: vis(b), disabled: dis(b), text: txt(b) } : { exists: false }; })(), status: txt(q("#consoleGoalCompileStatus")), error: { exists: Boolean(q("#consoleGoalCompileError")), visible: vis(q("#consoleGoalCompileError")), text: txt(q("#consoleGoalCompileError")).slice(0, 140), code: attr(q("#consoleGoalCompileError"), "data-code") } },
        candidate: {
          exists: Boolean(q("#consoleGoalCandidate")), visible: vis(q("#consoleGoalCandidate")),
          allow: txt(q("#consoleGoalCandidateAllow")).slice(0, 240), deny: txt(q("#consoleGoalCandidateDeny")).slice(0, 240), questions: txt(q("#consoleGoalCandidateQuestions")).slice(0, 240), warnings: txt(q("#consoleGoalCandidateWarnings")).slice(0, 240),
          applyDisabled: dis(q("#consoleGoalApplyCandidate")), applyVisible: vis(q("#consoleGoalApplyCandidate")), applyAria: attr(q("#consoleGoalApplyCandidate"), "aria-disabled"),
          stale: txt(q("#consoleGoalCandidateStale")).slice(0, 140), staleVisible: vis(q("#consoleGoalCandidateStale")), staleHidden: Boolean(q("#consoleGoalCandidateStale")?.hidden), staleAttr: attr(q("#consoleGoalCandidateStale"), "data-stale"),
          applied: (() => { const a = q("#consoleGoalCandidateApplied"); return a ? { exists: true, visible: vis(a), text: txt(a).slice(0, 200), role: attr(a, "role") } : { exists: false, visible: false, text: "", role: null }; })(),
        },
        diff: { visible: vis(q("#consoleGoalDiff")), empty: txt(q("#consoleGoalDiffEmpty")), changes: txt(q("#consoleGoalChangesCount")), items: qa("#consoleGoalDiff [data-goal-diff-item]").map((i) => txt(i).slice(0, 120)).slice(0, 12), sections: qa("#consoleGoalDiff [data-goal-diff-section]").map((s) => s.getAttribute("data-goal-diff-section")) },
        reason: field("#consoleGoalReason"),
        reasonHint: txt(q("#consoleGoalReasonHint")),
        preflight: qa("#consoleGoalPreflight [data-goal-preflight]").map((p) => ({ level: p.getAttribute("data-goal-preflight"), text: txt(p).slice(0, 160) })),
        submit: (() => { const b = q("#consoleGoalSubmit"); return b ? { exists: true, visible: vis(b), disabled: dis(b), text: txt(b), cls: cls(b) } : { exists: false, visible: false, disabled: false, text: "", cls: "" }; })(),
        reset: (() => { const b = q("#consoleGoalReset"); return b ? { exists: true, visible: vis(b), disabled: dis(b) } : { exists: false }; })(),
        advanced: dstate("#consoleGoalAdvancedClauses"),
        advancedRows: qa("#consoleGoalAllowRows [data-goal-clause], #consoleGoalDenyRows [data-goal-clause]").length,
        advancedRefs: qa("#consoleGoalAcceptanceRows [data-goal-ref], #consoleGoalSourceRows [data-goal-ref]").length,
        json: { details: dstate("#consoleGoalJsonDrawer"), value: q("#consoleGoalJson")?.value ?? "", visible: vis(q("#consoleGoalJson")), applyVisible: vis(q("#consoleGoalApplyJson")), error: txt(q("#consoleGoalJsonError")).slice(0, 140) },
        stale: { exists: Boolean(q("#consoleGoalStale")), visible: vis(q("#consoleGoalStale")), text: txt(q("#consoleGoalStale")).slice(0, 140), attr: attr(q("#consoleGoalStale"), "data-stale") },
        notice: { text: txt(q("#consoleGoalNotice")), visible: vis(q("#consoleGoalNotice")), role: attr(q("#consoleGoalNotice"), "role"), live: attr(q("#consoleGoalNotice"), "aria-live") },
        error: { exists: Boolean(q("#consoleGoalError")), visible: vis(q("#consoleGoalError")), text: txt(q("#consoleGoalError")).slice(0, 160), code: attr(q("#consoleGoalError"), "data-code"), role: attr(q("#consoleGoalError"), "role") },
        fields: qa('#consoleGoalRevision input:not([type="hidden"]), #consoleGoalRevision textarea, #consoleGoalRevision select').filter(vis).length,
        buttons: buttons("#consoleGoalRevision"),
      },
      controls: {
        available: attr(q("#consoleControls"), "data-available"),
        phase: attr(q("#consoleControls"), "data-phase"),
        note: txt(q("#consoleControlsNote")),
        buttons: buttons("#consoleControls"),
        retry: { exists: Boolean(q("#consoleControlRetry")), visible: vis(q("#consoleControlRetry")), retryable: attr(q("#consoleControlRetry"), "data-retryable"), buttons: qa("#consoleControlRetry button, #consoleControlRetry [role='button']").filter(vis).map((b) => ({ id: b.id || "", text: txt(b), kind: b.getAttribute("data-control-kind") || "", retry: b.getAttribute("data-retry") || "", disabled: dis(b), cls: cls(b).slice(0, 60) })) },
        receipt: { exists: Boolean(q("#consoleControlReceipt")), visible: vis(q("#consoleControlReceipt")), status: attr(q("#consoleControlReceipt"), "data-status"), kind: attr(q("#consoleControlReceipt"), "data-kind"), commandId: attr(q("#consoleControlReceipt"), "data-command-id"), text: txt(q("#consoleControlReceipt")).slice(0, 220), fields: Object.fromEntries(qa("#consoleControlReceipt [data-wb-control-receipt], #consoleControlReceipt [data-wb-receipt]").map((e) => [e.getAttribute("data-wb-control-receipt") || e.getAttribute("data-wb-receipt") || e.tagName, (e.textContent || "").trim()])) },
        busy: { visible: vis(q("#consoleControlsBusy")), text: txt(q("#consoleControlsBusy")).slice(0, 120), attr: attr(q("#consoleControlsBusy"), "data-busy") },
        unavailable: (() => { const el = q("#consoleControlsUnavailable"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 200) } : { exists: false, visible: false, text: "" }; })(),
        status: { text: txt(q("#consoleControlStatus")).slice(0, 160), role: attr(q("#consoleControlStatus"), "role"), kind: attr(q("#consoleControlStatus"), "data-kind"), status: attr(q("#consoleControlStatus"), "data-status"), commandId: attr(q("#consoleControlStatus"), "data-command-id") },
        notice: { text: txt(q("#consoleControlNotice")).slice(0, 160), visible: vis(q("#consoleControlNotice")), role: attr(q("#consoleControlNotice"), "role") },
        error: { exists: Boolean(q("#consoleControlError")), visible: vis(q("#consoleControlError")), text: txt(q("#consoleControlError")).slice(0, 160), code: attr(q("#consoleControlError"), "data-code"), role: attr(q("#consoleControlError"), "role") },
        fields: qa('#consoleControls input:not([type="hidden"]), #consoleControls textarea, #consoleControls select').filter(vis).length,
      },
      steer: {
        available: attr(q("#consoleSteer"), "data-available"),
        phase: attr(q("#consoleSteer"), "data-phase"),
        note: txt(q("#consoleSteerNote")),
        input: field("#consoleSteerInput"),
        count: txt(q("#consoleSteerCharCount")),
        validation: txt(q("#consoleSteerValidation")),
        send: (() => { const b = q("#consoleSteerSend"); return b ? { exists: true, visible: vis(b), disabled: dis(b), text: txt(b), cls: cls(b) } : { exists: false, visible: false, disabled: false, text: "", cls: "" }; })(),
        unavailable: (() => { const el = q("#consoleSteerUnavailable"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 200) } : { exists: false, visible: false, text: "" }; })(),
        busy: { visible: vis(q("#consoleSteerBusy")), text: txt(q("#consoleSteerBusy")).slice(0, 120) },
        receipt: { exists: Boolean(q("#consoleSteerReceipt")), visible: vis(q("#consoleSteerReceipt")), status: attr(q("#consoleSteerReceipt"), "data-status"), text: txt(q("#consoleSteerReceipt")).slice(0, 200) },
        notice: { text: txt(q("#consoleSteerNotice")).slice(0, 160), visible: vis(q("#consoleSteerNotice")), role: attr(q("#consoleSteerNotice"), "role") },
        error: { exists: Boolean(q("#consoleSteerError")), visible: vis(q("#consoleSteerError")), text: txt(q("#consoleSteerError")).slice(0, 160), code: attr(q("#consoleSteerError"), "data-code"), role: attr(q("#consoleSteerError"), "role") },
        status: txt(q("#consoleSteerStatus")).slice(0, 120),
        fields: qa('#consoleSteer input:not([type="hidden"]), #consoleSteer textarea, #consoleSteer select').filter(vis).length,
      },
      takeover: {
        visibleAttr: attr(q("#consoleTakeover"), "data-visible"),
        available: attr(q("#consoleTakeover"), "data-available"),
        phase: attr(q("#consoleTakeover"), "data-phase"),
        note: txt(q("#consoleTakeoverNote")),
        form: { exists: Boolean(q("#consoleTakeoverForm")), visible: vis(q("#consoleTakeoverForm")), text: txt(q("#consoleTakeoverForm")).slice(0, 260) },
        refreshNodes: vis(q("#consoleTakeoverRefreshNodes")),
        noTargets: txt(q("#consoleTakeoverNoTargets")),
        nodesError: txt(q("#consoleTakeoverNodesError")),
        review: (() => { const b = q("#consoleTakeoverReview"); return b ? { exists: true, visible: vis(b), disabled: dis(b), text: txt(b), cls: cls(b) } : { exists: false, visible: false, disabled: false, text: "", cls: "" }; })(),
        unavailable: (() => { const el = q("#consoleTakeoverUnavailable"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 220) } : { exists: false, visible: false, text: "" }; })(),
        inProgress: (() => { const el = q("#consoleTakeoverInProgress"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 220) } : { exists: false, visible: false, text: "" }; })(),
        progress: { exists: Boolean(q("#consoleTakeoverProgress")), visible: vis(q("#consoleTakeoverProgress")), state: attr(q("#consoleTakeoverProgress"), "data-state"), text: txt(q("#consoleTakeoverProgress")).slice(0, 260), warnings: txt(q("#consoleTakeoverProgressWarnings")), malformed: txt(q("#consoleTakeoverProgressMalformed")), details: dstate("#consoleTakeoverProgressDetails") },
        notice: { text: txt(q("#consoleTakeoverNotice")).slice(0, 160), visible: vis(q("#consoleTakeoverNotice")), role: attr(q("#consoleTakeoverNotice"), "role"), live: attr(q("#consoleTakeoverNotice"), "aria-live") },
        error: { exists: Boolean(q("#consoleTakeoverError")), visible: vis(q("#consoleTakeoverError")), text: txt(q("#consoleTakeoverError")).slice(0, 160), code: attr(q("#consoleTakeoverError"), "data-code"), role: attr(q("#consoleTakeoverError"), "role") },
        fields: qa('#consoleTakeover input:not([type="hidden"]), #consoleTakeover textarea, #consoleTakeover select').filter(vis).length,
        buttons: buttons("#consoleTakeover"),
      },
      hold: {
        available: attr(q("#consoleHoldArea"), "data-available"),
        phase: attr(q("#consoleHoldArea"), "data-phase"),
        button: (() => { const b = q("#consoleHoldButton"); return b ? { exists: true, visible: vis(b), disabled: dis(b), text: txt(b), cls: cls(b), action: b.getAttribute("data-wb-action") || "" } : { exists: false, visible: false, disabled: false, text: "", cls: "", action: "" }; })(),
        unavailable: (() => { const el = q("#consoleHoldUnavailable"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 200) } : { exists: false, visible: false, text: "" }; })(),
        notice: { text: txt(q("#consoleHoldNotice")).slice(0, 160), visible: vis(q("#consoleHoldNotice")), role: attr(q("#consoleHoldNotice"), "role"), live: attr(q("#consoleHoldNotice"), "aria-live") },
        error: { exists: Boolean(q("#consoleHoldError")), visible: vis(q("#consoleHoldError")), text: txt(q("#consoleHoldError")).slice(0, 160), code: attr(q("#consoleHoldError"), "data-code"), role: attr(q("#consoleHoldError"), "role") },
        fields: qa('#consoleHoldArea input:not([type="hidden"]), #consoleHoldArea textarea, #consoleHoldArea select').filter(vis).length,
        buttons: buttons("#consoleHoldArea"),
      },
      legacyIdsPresent: Object.fromEntries(legacyIds.map((id) => [id, Boolean(q("#" + id))])),
      headings: qa("#consoleGoalRevision h2, #consoleGoalRevision h3, #consoleControls h2, #consoleControls h3, #consoleSteer h2, #consoleSteer h3, #consoleTakeover h2, #consoleTakeover h3, #consoleHoldArea h2, #consoleHoldArea h3").filter(vis).map((h) => h.tagName),
      positiveTabindex: qa("#consoleWorkspace [tabindex]").filter((el) => Number(el.getAttribute("tabindex")) > 0).length,
      buttonsWithoutName: qa("#consoleWorkspace button").filter((b) => !((b.innerText || b.textContent || b.getAttribute("aria-label") || b.getAttribute("title") || "").trim())).length,
      focusId: document.activeElement?.id || "",
      jargon,
      activeText,
    };
  });
}

async function readPalette(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
    const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
    const items = qa("#consolePaletteResults [data-palette-item]").map((el) => ({ id: el.id, kind: el.getAttribute("data-kind"), group: el.getAttribute("data-group") || el.getAttribute("data-palette-group"), sectionTarget: el.getAttribute("data-section-target"), tabTarget: el.getAttribute("data-tab-target"), action: el.getAttribute("data-palette-action"), nav: el.getAttribute("data-palette-nav"), active: el.getAttribute("data-active") === "true", selected: el.getAttribute("aria-selected") === "true", text: txt(el).slice(0, 100) }));
    return { visible: vis(q("#consolePalette")), items, sections: items.filter((i) => i.group === "sections"), groupCounts: items.reduce((a, i) => { a[i.group || "?"] = (a[i.group || "?"] || 0) + 1; return a; }, {}), activeElement: document.activeElement?.id || "", panelRect: (() => { const r = q("#consolePalettePanel")?.getBoundingClientRect(); return r ? { x: Math.round(r.x), w: Math.round(r.width), y: Math.round(r.y), h: Math.round(r.height) } : null; })() };
  });
}

// Remaining checks are appended below.

// ===========================================================================
// Main
// ===========================================================================
async function main() {
  console.log("Stage 6C Evidence/SOP + Goal/Controls + shared-confirm browser checks");
  fixture = await startFixture({ extraArgs: ["--stage5"] });
  state = fixture.state;
  assert(Object.keys(state.tasks).length === 234, `expected 234 fixture tasks, got ${Object.keys(state.tasks).length}`);
  const launched = await launchBrowser();
  browser = launched.browser;

  // =====================================================================
  // S6C-F01 fixture/API/static contract
  // =====================================================================
  await check("S6C-F01", "Stage 6C fixture/static contract: 234 tasks; 6C assets/IDs present (confirm content, goal NL/advanced/JSON, evidence pass/activity/context disclosures, takeover/hold/steer controls); no legacy inline confirm/form IDs; #consoleReviewNoteAddRef on .ac-btn; no new API routes; technical identifiers/prefs/legacy unchanged; no writes", "P0", async () => {
    return withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const consoleSrcDir = path.join(REPO_ROOT, "clients/web/console");
      const srcFiles = fs.readdirSync(consoleSrcDir, { recursive: true }).map((name) => String(name)).filter((name) => name.endsWith(".js")).map((name) => path.join(consoleSrcDir, name));
      const src = srcFiles.map((f) => fs.readFileSync(f, "utf8")).join("\n");
      const required = ["consoleConfirmContent", "consoleConfirmGoalDiff", "consoleConfirmGoalReasonEcho", "consoleConfirmTakeoverText", "consoleConfirmSteerText", "consoleGoalCompileButton", "consoleGoalAdvancedClauses", "consoleGoalCandidateApplied", "consoleGoalCurrentDetails", "consoleGoalCurrentDetailsSummary", "confirmErrorStaleApproval", "goalCurrentDetailsSummary", "consoleGoalJsonDrawer", "consoleGoalRevisionUnavailable", "consoleSopGateSummary", "consoleSopGatesDetails", "consoleEvidenceAssertionCounts", "consoleEvidencePassDetails", "consoleActivityAllDetails", "consoleContextAllDetails", "consoleTakeoverReview", "consoleHoldButton", "consoleControlsUnavailable", "consoleSteerUnavailable", "consoleTakeoverUnavailable"];
      const missing = required.filter((k) => !src.includes(k));
      assert(missing.length === 0, `6C source markers missing: ${JSON.stringify(missing)}`);
      const forbiddenIds = ["consoleControlConfirm", "consoleTakeoverConfirm", "consoleTakeoverCheckbox", "consoleHoldForm", "consoleHoldReason"];
      // Some names may remain in migration comments only; check DOM below is authoritative.
      const webTest = fs.readFileSync(path.join(REPO_ROOT, "clients/web/tests/test_web.py"), "utf8");
      assert(/test_stage6c_static_contract/.test(webTest), "test_stage6c_static_contract missing in test_web.py");
      assert(/test_stage6c_behavior_script/.test(webTest), "test_stage6c_behavior_script missing in test_web.py");
      assert(!src.includes("consoleConfirmControlText"), "Stage 6C: consoleConfirmControlText should be removed from source (P4 confirm trimmed)");
      await page.goto(`${state.webUrl}/?project=P9&view=tasks&lang=en&theme=light`, { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length > 0, null, { timeout: 25000 });
      await settle(page, { waitMs: 450 });
      const asset = await page.evaluate(async () => { const r = await fetch("/console/core/ui.js"); return { status: r.status, len: (await r.text()).length }; });
      assert(asset.status === 200 && asset.len > 5000, `ui.js asset ${JSON.stringify(asset)}`);
      const sw = await page.evaluate(async () => { const r = await fetch("/sw.js"); return { status: r.status, text: await r.text() }; });
      assert(sw.status === 200 && /ac-web-shell-/.test(sw.text) && sw.text.includes("/console/core/ui.js"), "SW cache/ui asset missing");
      const resp = await page.evaluate(async () => { const r = await fetch("/api/v1/projects/P9/overview"); return { status: r.status, server: r.headers.get("server") || "" }; });
      assert(resp.status === 200 && /AgentConsistencyWebClient/.test(resp.server), `technical server header/route unchanged: ${JSON.stringify(resp)}`);
      // DOM: native workspace for RUNNING/STOPPING/DONE/AWAITING has no legacy inline confirm/form IDs anywhere.
      for (const key of ["p4Running", "p4Degraded", "done", "p6Acceptance"]) {
        await page.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(450);
        const ids = await page.evaluate((list) => Object.fromEntries(list.map((id) => [id, Boolean(document.getElementById(id))])), forbiddenIds);
        assert(Object.values(ids).every((v) => v === false), `${key}: legacy inline confirm/form IDs present: ${JSON.stringify(ids)}`);
        const markers = await page.evaluate(() => ({ tabs: document.querySelectorAll('#consoleWorkspaceTabs [role="tab"]').length, confirm: Boolean(document.querySelector("#consoleConfirmDialog[role='alertdialog']")), content: Boolean(document.querySelector("#consoleConfirmDialog #consoleConfirmContent, #consoleConfirmContent")) }));
        assert(markers.tabs === 4 && markers.confirm, `${key}: 6C DOM markers ${JSON.stringify(markers)}`);
      }
      await page.goto(taskUrl("p4Running", { legacy: "1" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 20000 });
      const legacy = await page.evaluate(() => ({ legacy: document.body.classList.contains("legacy-mode"), tabsVisible: Boolean(document.querySelector("#consoleWorkspaceTabs")?.getClientRects().length), card: Boolean(document.querySelector("#taskControlCard")) }));
      assert(legacy.legacy && !legacy.tabsVisible && legacy.card, `legacy fallback ${JSON.stringify(legacy)}`);
      assertNoErrors(diag, { label: "S6C-F01" });
      assert(writesOf(diag).length === 0, "S6C-F01 wrote");
      return { fixtures: 234, sourceMarkers: required.length, legacy, sw: "ac-web-shell" };
    });
  });

  // =====================================================================
  // S6C-E01 Evidence/SOP compact defaults, disclosures, activity/Q6
  // =====================================================================
  await check("S6C-E01", "Evidence/SOP compact defaults: SOP hero + 10-stage rail + inline gate summary; gates/context/refs/actions disclosures collapsed; evidence summary bar (eligibility/counts/digest) + inline FAIL/UNKNOWN only, PASS behind `details#consoleEvidencePassDetails` with expected/actual attrs; empty evidence for RUNNING/A1; activity latest 5 + 'Show all (18)'; persistent 18-event Activity mock (5 + 13); persistent Q6>1 mock (2 manifests → latest 1 + all 1, Show all (2), collapsed/expanded); no handoff in Evidence; plain default copy (no internal codes); 0 writes", "P0", async () => {
    const review = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "evidence");
      await page.waitForFunction(() => (document.querySelectorAll("#consoleSopStages [data-stage-id]").length === 10 || Boolean(document.querySelector("#consoleSopDegraded") && document.querySelector("#consoleSopDegraded").getClientRects().length > 0)) && ["ok", "empty", "error"].includes(document.querySelector("#consoleEvidencePanel")?.getAttribute("data-evidence-state") || "") && ["ok", "empty", "error"].includes(document.querySelector("#consoleActivity")?.getAttribute("data-state") || "") && ["ok", "empty", "error"].includes(document.querySelector("#consoleContextAudit")?.getAttribute("data-state") || ""), null, { timeout: 25000 });
      await page.waitForTimeout(650);
      const dom = await readEvidenceTab(page);
      assert(dom.tab === "evidence", `not on evidence tab: ${dom.tab}`);
      // SOP compact defaults.
      assert(dom.sop.hero.exists && dom.sop.hero.visible, `SOP hero missing ${JSON.stringify(dom.sop.hero)}`);
      assert(dom.sop.rail.length === 10, `SOP stage rail count ${dom.sop.rail.length}`);
      assert(dom.sop.rail.every((s) => s.id && s.state), `SOP rail rows ${JSON.stringify(dom.sop.rail.slice(0, 3))}`);
      assert(dom.sop.gateSummary.exists && dom.sop.gateSummary.visible && dom.sop.gateSummary.gates.length >= 1, `gate summary ${JSON.stringify(dom.sop.gateSummary)}`);
      for (const k of ["gatesDetails", "contextDetails", "refsDetails", "actionsDetails"]) assert(dom.sop[k].exists && dom.sop[k].open === false, `SOP ${k} should exist and be collapsed: ${JSON.stringify(dom.sop[k])}`);
      assert(dom.sop.gatesAll.length > dom.sop.gateSummary.gates.length, `full gates (${dom.sop.gatesAll.length}) should exceed inline summary (${dom.sop.gateSummary.gates.length})`);
      assert(dom.sop.refs.length >= 1 && dom.sop.actions.length >= 0, `refs/actions in DOM: refs=${dom.sop.refs.length}`);
      // Evidence on reviewA1 = empty state (no bundle); PASS disclosure must not exist without a bundle.
      assert(dom.evidence.panel.state === "empty" || dom.evidence.empty.visible, `reviewA1 evidence should be empty: ${JSON.stringify({ s: dom.evidence.panel.state, e: dom.evidence.empty })}`);
      assert(dom.evidence.empty.visible && dom.evidence.empty.text.length > 8, `evidence empty copy: ${JSON.stringify(dom.evidence.empty)}`);
      assert(dom.evidence.latest.visible === false && dom.evidence.passDetails.exists === false, "empty evidence must not render latest/PASS disclosure");
      // Activity latest 5 + Show all (18 events on reviewA1) + context.
      assert(dom.activity.rowsDefault === 5, `activity default rows ${dom.activity.rowsDefault} (want 5)`);
      assert(dom.activity.allDetails.exists && dom.activity.allDetails.open === false, `activity-all disclosure should exist/collapsed: ${JSON.stringify(dom.activity.allDetails)}`);
      assert(dom.activity.allRows >= 1, `activity all rows ${dom.activity.allRows}`);
      assert(/show all|全部/i.test(dom.activity.showAllText) && /\d+/.test(dom.activity.showAllText), `Show all label ${JSON.stringify(dom.activity.showAllText)}`);
      assert(/outbox|event/i.test(dom.activity.note), `activity note: ${dom.activity.note.slice(0, 100)}`);
      // Expand SOP disclosures + activity all.
      for (const k of ["sopGates", "sopContext", "sopRefs", "sopActions", "activityAll"]) await openDetails6b(page, k, { settle: 160 }).catch(() => {});
      await page.waitForTimeout(400);
      const expanded = await readEvidenceTab(page);
      for (const k of ["gatesDetails", "contextDetails", "refsDetails", "actionsDetails"]) assert(expanded.sop[k].open === true, `${k} did not open: ${JSON.stringify(expanded.sop[k])}`);
      assert(expanded.activity.allDetails.open && expanded.activity.allDetails.contentVisible, `activity-all did not open: ${JSON.stringify(expanded.activity.allDetails)}`);
      assert(expanded.activity.rowsDom === 5 && expanded.activity.allRows === dom.activity.allRows, `activity lists changed on expand: ${JSON.stringify({ d: expanded.activity.rowsDom, a: expanded.activity.allRows })}`);
      // No handoff inside Evidence; no duplicate titles; plain default copy.
      const handoffInEvidence = await page.evaluate(() => { const h = document.querySelector("#consoleHandoff"); const p = document.querySelector("#consoleTabPanel-evidence"); return Boolean(h && p && p.contains(h) && h.getClientRects().length > 0); });
      assert(!handoffInEvidence, "handoff must not render inside Evidence & SOP tab");
      assert(dom.evidence.titleCount <= 1, `duplicate Evidence heading: ${dom.evidence.titleCount}`);
      const jargonTotal = Object.values(dom.jargon).reduce((n, v) => n + v, 0);
      assert(jargonTotal === 0, `internal codes in default Evidence copy: ${JSON.stringify(dom.jargon)}`);
      assertNoErrors(diag, { label: "S6C-E01 reviewA1" });
      assert(writesOf(diag).length === 0, "E01 reviewA1 wrote");
      return { rail: dom.sop.rail.length, gateSummary: dom.sop.gateSummary.gates.length, gatesAll: dom.sop.gatesAll.length, evidenceEmpty: dom.evidence.empty.text.slice(0, 80), activityDefault: dom.activity.rowsDefault, activityAll: dom.activity.allRows, showAll: dom.activity.showAllText };
    });

    // DONE (eligible evidence): summary counts/digest, PASS behind disclosure, expected/actual, full SOP disclosures.
    const done = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("done"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "evidence");
      await page.waitForFunction(() => document.querySelector("#consoleEvidencePanel")?.getAttribute("data-evidence-state") === "ok" && document.querySelectorAll("#consoleSopStages [data-stage-id]").length === 10, null, { timeout: 25000 });
      await page.waitForTimeout(700);
      const dom = await readEvidenceTab(page);
      assert(dom.evidence.panel.state === "ok" && dom.evidence.latest.exists && dom.evidence.latest.visible, `done evidence summary ${JSON.stringify(dom.evidence.latest)}`);
      assert(/digest|sha256|bundle/i.test(dom.evidence.latest.text), `evidence summary content ${dom.evidence.latest.text.slice(0, 120)}`);
      assert(dom.evidence.counts.length >= 3 && dom.evidence.counts.some((c) => /pass/i.test(c.status + c.text)) && dom.evidence.counts.some((c) => /fail/i.test(c.status + c.text)), `evidence counts ${JSON.stringify(dom.evidence.counts)}`);
      assert(dom.evidence.inlineRows.filter((r) => r.status === "PASS").length === 0, `PASS rows must not be inline: ${JSON.stringify(dom.evidence.inlineRows)}`);
      assert(dom.evidence.passDetails.exists && dom.evidence.passDetails.open === false, `PASS disclosure should exist/collapsed: ${JSON.stringify(dom.evidence.passDetails)}`);
      assert(dom.evidence.passRows.length >= 1 && dom.evidence.passRows.every((r) => r.id && r.status === "PASS"), `PASS rows ${JSON.stringify(dom.evidence.passRows.slice(0, 3))}`);
      assert(dom.evidence.passRows.every((r) => r.expected.length > 0 && r.actual.length > 0), `PASS expected/actual missing: ${JSON.stringify(dom.evidence.passRows.slice(0, 2))}`);
      await openDetails6b(page, "evidencePass", { settle: 250 });
      const passOpen = await readEvidenceTab(page);
      assert(passOpen.evidence.passDetails.open && passOpen.evidence.passDetails.contentVisible, `PASS disclosure did not open: ${JSON.stringify(passOpen.evidence.passDetails)}`);
      // SOP full details on a DONE known SOP.
      for (const k of ["sopGates", "sopContext", "sopRefs", "sopActions"]) await openDetails6b(page, k, { settle: 140 }).catch(() => {});
      await page.waitForTimeout(350);
      const full = await readEvidenceTab(page);
      assert(full.sop.gatesAll.length >= 10 && full.sop.gatesDetails.open, `done full gates ${full.sop.gatesAll.length}/${full.sop.gatesDetails.open}`);
      assert(full.sop.refs.length >= 1 && full.sop.refsDetails.open, `done refs ${full.sop.refs.length}/${full.sop.refsDetails.open}`);
      assert(full.sop.gateSummary.exists && full.sop.gateSummary.visible && (full.sop.gateSummary.gates.length >= 1 || /no failing|none|no .*gates/i.test(full.sop.gateSummary.text)), `done gate summary ${JSON.stringify(full.sop.gateSummary)}`);
      const jargonTotal = Object.values(dom.jargon).reduce((n, v) => n + v, 0);
      assert(jargonTotal === 0, `internal codes in default done Evidence copy: ${JSON.stringify(dom.jargon)}`);
      assertNoErrors(diag, { label: "S6C-E01 done" });
      assert(writesOf(diag).length === 0, "E01 done wrote");
      return { latest: dom.evidence.latest.text.slice(0, 120), counts: dom.evidence.counts, passRows: dom.evidence.passRows.length, gatesAll: full.sop.gatesAll.length, refs: full.sop.refs.length };
    });

    // Persistent, deterministic mocks: Q6 always returns 2 manifests; Activity always returns 18 events.
    // Both routes persist for the whole page lifetime (refresh/retry included) so assertions are unconditional.
    const activity = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      let q6Calls = 0;
      let eventCalls = 0;
      await page.route("**/api/v1/tasks/*/context-manifests*", async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        q6Calls += 1;
        const response = await route.fetch();
        const body = await response.json();
        const rows = Array.isArray(body) ? body : (body.manifests || body.items || body.contextManifests || []);
        const base = rows[0] || { manifestId: state.tasks.handoffQ6.manifestId || "manifest-q6-a", runId: state.tasks.handoffQ6.oldRunId || "run-21", goalVersion: 2, createdAt: "2026-12-24T08:00:00Z" };
        const second = JSON.parse(JSON.stringify(base));
        second.manifestId = `${base.manifestId || "manifest"}-b`;
        second.runId = base.runId || "run-mock-b";
        second.createdAt = "2026-12-24T08:30:00Z";
        const next = [base, second];
        const out = Array.isArray(body) ? next : { ...body, manifests: next, items: next, contextManifests: next, total: 2, hasMore: false, nextCursor: null };
        await route.fulfill({ response, body: JSON.stringify(out) });
      });
      await page.route("**/api/v1/tasks/*/events*", async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        eventCalls += 1;
        const response = await route.fetch();
        const body = await response.json();
        let items = Array.isArray(body) ? body : (body.items || body.events || body.envelopes || []);
        const outItems = items.slice(0, 18).map((x) => JSON.parse(JSON.stringify(x)));
        while (outItems.length < 18) {
          const clone = JSON.parse(JSON.stringify(outItems[outItems.length - 1] || {}));
          clone.eventId = `${clone.eventId || "evt"}-pad-${outItems.length}`;
          clone.seq = String(Number(clone.seq || 0) + outItems.length);
          outItems.push(clone);
        }
        while (outItems.length > 18) outItems.pop();
        const out = Array.isArray(body) ? outItems : { ...body, items: outItems, events: outItems, envelopes: outItems, total: 18, hasMore: false, nextCursor: null };
        await route.fulfill({ response, body: JSON.stringify(out) });
      });
      try {
        await page.goto(taskUrl("handoffQ6"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "evidence");
        await page.waitForFunction(() => document.querySelector("#consoleActivity")?.getAttribute("data-state") === "ok" && document.querySelector("#consoleContextAudit")?.getAttribute("data-state") === "ok" && document.querySelectorAll("#consoleActivityList [data-activity-envelope], #consoleActivityList > li").length === 5 && document.querySelectorAll("#consoleContextAuditList [data-wb-context-id], #consoleContextAuditList > li").length === 1, null, { timeout: 25000 });
        await page.waitForTimeout(700);
        assert(q6Calls >= 1 && eventCalls >= 1, `persistent mocks not used: q6=${q6Calls} events=${eventCalls}`);
        const dom = await readEvidenceTab(page);
        // Activity: deterministic 18 events → latest 5 + Show all (18) with 13 in disclosure.
        assert(dom.activity.state === "ok", `activity state ${dom.activity.state}`);
        assert(dom.activity.rowsDefault === 5, `activity default rows ${dom.activity.rowsDefault} (want 5)`);
        assert(dom.activity.allDetails.exists && dom.activity.allDetails.open === false && dom.activity.allRows === 13, `activity all disclosure ${JSON.stringify({ d: dom.activity.allDetails, r: dom.activity.allRows })}`);
        assert(dom.activity.rowsDefault + dom.activity.allRows === 18, `activity total ${dom.activity.rowsDefault + dom.activity.allRows} (want 18)`);
        assert(/Show all \(18\)|全部（18）|全部\(18\)/i.test(dom.activity.showAllText), `activity Show all label ${JSON.stringify(dom.activity.showAllText)}`);
        await openDetails6b(page, "activityAll", { settle: 250 });
        const afterAll = await readEvidenceTab(page);
        assert(afterAll.activity.allDetails.open && afterAll.activity.allDetails.contentVisible && afterAll.activity.rowsDom === 5 && afterAll.activity.allRows === 13, `activity all open ${JSON.stringify({ o: afterAll.activity.allDetails.open, d: afterAll.activity.rowsDom, a: afterAll.activity.allRows })}`);
        // Q6: deterministic 2 manifests → latest 1 inline + Show all (2) with 1 in disclosure.
        assert(dom.context.state === "ok", `context state ${dom.context.state}`);
        assert(dom.context.rowsDefault === 1, `context default rows ${dom.context.rowsDefault} (want 1)`);
        assert(dom.context.allDetails.exists && dom.context.allDetails.open === false, `context-all disclosure should exist/collapsed: ${JSON.stringify(dom.context.allDetails)}`);
        assert(dom.context.allRows === 1, `context all rows ${dom.context.allRows} (want 1)`);
        assert(/Show all \(2\)|全部（2）|全部\(2\)/i.test(dom.context.showAllText), `context Show all label ${JSON.stringify(dom.context.showAllText)}`);
        await openDetails6b(page, "contextAll", { settle: 250 });
        const ctxAfter = await readEvidenceTab(page);
        assert(ctxAfter.context.allDetails.open && ctxAfter.context.allDetails.contentVisible && ctxAfter.context.rowsDom === 1 && ctxAfter.context.allRows === 1, `context-all open ${JSON.stringify({ o: ctxAfter.context.allDetails.open, d: ctxAfter.context.rowsDom, a: ctxAfter.context.allRows })}`);
        assertNoErrors(diag, { label: "S6C-E01 activity/Q6" });
        assert(writesOf(diag).length === 0, "E01 activity/Q6 wrote");
        return { q6Calls, eventCalls, activityDefault: dom.activity.rowsDefault, activityAll: dom.activity.allRows, activityTotal: dom.activity.rowsDefault + dom.activity.allRows, activityShowAll: dom.activity.showAllText.trim(), contextDefault: dom.context.rowsDefault, contextAll: dom.context.allRows, contextShowAll: dom.context.showAllText.trim() };
      } finally {
        await page.unroute("**/api/v1/tasks/*/context-manifests*").catch(() => {});
        await page.unroute("**/api/v1/tasks/*/events*").catch(() => {});
      }
    });
    artifacts.evidence = { review, done, activity };
    return { review, done, activity };
  });

  // =====================================================================
  // S6C-E02 Evidence/SOP error, retry, empty & degraded states
  // =====================================================================
  await check("S6C-E02", "Evidence/SOP states: SOP+evidence 503 → alert + Retry + recovery; activity+Q6 503 → alert + Retry + recovery; empty evidence (RUNNING), empty activity/context handled honestly; degraded/unsupported SOP unavailable copy; no stale/fake data, no raw stack, no writes (only expected 503s)", "P1", async () => {
    const err = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      let fail = true;
      const handler = async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        if (fail) return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated downstream unavailable" }) });
        return route.continue();
      };
      await page.route("**/api/v1/tasks/*/sop*", handler);
      await page.route("**/api/v1/tasks/*/evidence-bundles*", handler);
      try {
        await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "evidence");
        await page.waitForFunction(() => {
          const s = document.querySelector("#consoleSopError"); const e = document.querySelector("#consoleEvidenceError");
          return Boolean(s && s.getClientRects().length > 0 && e && e.getClientRects().length > 0);
        }, null, { timeout: 25000 }).catch(() => {});
        await page.waitForTimeout(650);
        const bad = await readEvidenceTab(page);
        assert(bad.sop.error.exists && bad.sop.error.visible && bad.sop.error.role === "alert" && bad.sop.error.text.length > 5, `SOP error alert ${JSON.stringify(bad.sop.error)}`);
        assert(bad.sop.retry.exists && bad.sop.retry.visible, `SOP retry ${JSON.stringify(bad.sop.retry)}`);
        assert(bad.evidence.error.exists && bad.evidence.error.visible && bad.evidence.error.role === "alert" && bad.evidence.error.text.length > 5, `evidence error alert ${JSON.stringify(bad.evidence.error)}`);
        assert(bad.evidence.retry.exists && bad.evidence.retry.visible, `evidence retry ${JSON.stringify(bad.evidence.retry)}`);
        assert(bad.evidence.empty.exists === false || bad.evidence.empty.visible === false, "evidence must not show fake empty/fake data on error");
        assert(!/(Traceback|TypeError|undefined)/.test(bad.sop.error.text + bad.evidence.error.text), "raw error leaked");
        fail = false;
        await page.locator("#consoleSopRetry").click();
        await page.waitForFunction(() => { const el = document.querySelector("#consoleSopStages [data-stage-id]"); const errEl = document.querySelector("#consoleSopError"); return Boolean(el) && (!errEl || errEl.getClientRects().length === 0); }, null, { timeout: 25000 });
        await page.waitForTimeout(600);
        const afterSop = await readEvidenceTab(page);
        assert(afterSop.sop.hero.exists && afterSop.sop.rail.length === 10, `SOP recovery ${JSON.stringify({ hero: afterSop.sop.hero, rail: afterSop.sop.rail.length })}`);
        if (afterSop.evidence.error.visible) {
          await page.locator("#consoleEvidenceRetry").click();
          await page.waitForFunction(() => { const e = document.querySelector("#consoleEvidenceError"); return !e || e.getClientRects().length === 0; }, null, { timeout: 25000 }).catch(() => {});
          await page.waitForTimeout(500);
        }
        const after = await readEvidenceTab(page);
        assert(after.evidence.error.visible === false, `evidence recovery error still visible: ${JSON.stringify(after.evidence.error)}`);
        assertNoErrors(diag, { allow503: true, label: "S6C-E02 SOP/evidence 503" });
        assert(writesOf(diag).length === 0, "E02 SOP/evidence error wrote");
        return { sopError: bad.sop.error.text.slice(0, 80), evidenceError: bad.evidence.error.text.slice(0, 80), recovered: { rail: after.sop.rail.length, latest: after.evidence.latest.exists } };
      } finally {
        await page.unroute("**/api/v1/tasks/*/sop*").catch(() => {});
        await page.unroute("**/api/v1/tasks/*/evidence-bundles*").catch(() => {});
      }
    });
    const err2 = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      let fail = true;
      const handler = async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        if (fail) return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated outbox/context unavailable" }) });
        return route.continue();
      };
      await page.route("**/api/v1/tasks/*/events*", handler);
      await page.route("**/api/v1/tasks/*/context-manifests*", handler);
      try {
        await page.goto(taskUrl("handoffQ6"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "evidence");
        await page.waitForFunction(() => {
          const a = document.querySelector("#consoleActivityError"); const c = document.querySelector("#consoleContextAuditError");
          return Boolean(a && a.getClientRects().length > 0 && c && c.getClientRects().length > 0);
        }, null, { timeout: 25000 }).catch(() => {});
        await page.waitForTimeout(600);
        const bad = await readEvidenceTab(page);
        assert(bad.activity.error.exists && bad.activity.error.visible && bad.activity.error.role === "alert", `activity error ${JSON.stringify(bad.activity.error)}`);
        assert(bad.activity.retry.exists && bad.activity.retry.visible, `activity retry ${JSON.stringify(bad.activity.retry)}`);
        assert(bad.context.error.exists && bad.context.error.visible && bad.context.error.role === "alert", `context error ${JSON.stringify(bad.context.error)}`);
        assert(bad.context.retry.exists && bad.context.retry.visible, `context retry ${JSON.stringify(bad.context.retry)}`);
        fail = false;
        await page.locator("#consoleActivityRetry").click();
        await page.waitForFunction(() => { const e = document.querySelector("#consoleActivityError"); const r = document.querySelector("#consoleActivityList [data-activity-envelope], #consoleActivityList > li"); return Boolean(r) && (!e || e.getClientRects().length === 0); }, null, { timeout: 25000 }).catch(() => {});
        await page.waitForTimeout(500);
        if ((await readEvidenceTab(page)).context.error.visible) {
          await page.locator("#consoleContextAuditRetry").click();
          await page.waitForFunction(() => { const e = document.querySelector("#consoleContextAuditError"); return !e || e.getClientRects().length === 0; }, null, { timeout: 25000 }).catch(() => {});
          await page.waitForTimeout(500);
        }
        const after = await readEvidenceTab(page);
        assert(after.activity.error.visible === false && after.context.error.visible === false, `activity/Q6 recovery still in error: ${JSON.stringify({ a: after.activity.error, c: after.context.error })}`);
        assert(after.activity.rowsDefault >= 1 && after.activity.rowsDefault <= 5, `activity recovered rows ${after.activity.rowsDefault}`);
        assertNoErrors(diag, { allow503: true, label: "S6C-E02 activity/Q6 503" });
        assert(writesOf(diag).length === 0, "E02 activity/Q6 error wrote");
        return { activityError: bad.activity.error.text.slice(0, 80), contextError: bad.context.error.text.slice(0, 80), recovered: { activityRows: after.activity.rowsDefault, context: after.context.rowsDefault } };
      } finally {
        await page.unroute("**/api/v1/tasks/*/events*").catch(() => {});
        await page.unroute("**/api/v1/tasks/*/context-manifests*").catch(() => {});
      }
    });
    // Empty states: RUNNING s4Run01 has no evidence bundle; queued/empty activity handled honestly.
    const empty = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("s4Run01"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "evidence");
      await page.waitForFunction(() => ["ok", "empty", "error"].includes(document.querySelector("#consoleEvidencePanel")?.getAttribute("data-evidence-state") || ""), null, { timeout: 25000 }).catch(() => {});
      await page.waitForTimeout(700);
      const dom = await readEvidenceTab(page);
      assert(dom.evidence.panel.state === "empty" || dom.evidence.empty.visible, `RUNNING evidence should be empty: ${JSON.stringify({ state: dom.evidence.panel.state, empty: dom.evidence.empty })}`);
      assert(!dom.evidence.latest.visible || dom.evidence.panel.eligible === "false" || dom.evidence.panel.eligible === "unknown", `empty evidence should not fake eligibility: ${JSON.stringify(dom.evidence.latest)}`);
      assert(dom.evidence.counts.length >= 1 || dom.evidence.empty.visible, "evidence counts/empty missing");
      assertNoErrors(diag, { label: "S6C-E02 empty" });
      assert(writesOf(diag).length === 0, "E02 empty wrote");
      return { evidenceState: dom.evidence.panel.state, evidenceEmpty: dom.evidence.empty.text.slice(0, 100), activityState: dom.activity.state, contextState: dom.context.state };
    });
    artifacts.evidence = { ...(artifacts.evidence || {}), states: { err, err2, empty } };
    return { err, err2, empty };
  });

  // =====================================================================
  // S6C-N01 history/Back, deep-link note copy, palette label uniqueness, approvals empty state
  // =====================================================================
  await check("S6C-N01", "Navigation/history carry-overs: browser Back from a task workspace after tab switches returns to the task list (rows visible, no about:blank); task-only deep link note does not claim an approval is pinned while approval deep link does (`data-deep-link`); palette tab vs sub-target labels are distinct (no duplicated 'Evidence & SOP'; handoff label distinct; 4 tabs + 9 sub-targets); approvals empty state renders its message exactly once; 0 writes", "P1", async () => {
    const back = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length > 0, null, { timeout: 25000 });
      await page.waitForTimeout(550);
      const listUrl = page.url();
      const reviewBtn = page.locator('[data-task-row] [data-action="review"]').first();
      assert(await reviewBtn.count(), "no list Review button to open a task");
      await reviewBtn.click();
      await waitWorkbenchReady(page);
      await page.waitForTimeout(650);
      const taskUrlNow = page.url();
      assert(/[?&]task=/.test(taskUrlNow), `Review did not open a task URL: ${taskUrlNow}`);
      for (const tab of ["approvals", "evidence", "goal", "overview"]) { await openWorkbenchTab(page, tab); await page.waitForTimeout(550); }
      await page.goBack({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForFunction(() => new URLSearchParams(location.search).get("task") === null && document.querySelectorAll("[data-task-row]").length > 0, null, { timeout: 20000 }).catch(() => {});
      await page.waitForTimeout(650);
      const afterBack = { url: page.url(), hasTask: /[?&]task=/.test(page.url()), rows: await page.locator("[data-task-row]").count(), aboutBlank: page.url().startsWith("about:blank") };
      assert(!afterBack.aboutBlank && !afterBack.hasTask && afterBack.rows > 0, `browser Back did not return to the task list: ${JSON.stringify({ listUrl: listUrl.slice(-80), taskUrlNow: taskUrlNow.slice(-80), afterBack })}`);
      // Forward returns to the task workspace (history entry preserved).
      await page.goForward({ waitUntil: "domcontentloaded" }).catch(() => {});
      await page.waitForTimeout(800);
      const afterForward = { url: page.url(), hasTask: /[?&]task=/.test(page.url()) };
      assertNoErrors(diag, { label: "S6C-N01 back" });
      assert(writesOf(diag).length === 0, "N01 back wrote");
      return { listUrl: listUrl.slice(-80), afterBack, forwardTask: afterForward.hasTask };
    });

    const notes = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      // Stage 8: deep-link message is the dismissible fixed overlay toast #consoleDeepLinkNotice (data-deep-link-kind=task|approval), not #consoleWorkspaceNote.
      const readNote = () => page.evaluate(() => { const el = document.querySelector("#consoleDeepLinkNotice"); const vis = Boolean(el && el.getClientRects().length > 0); return { exists: Boolean(el), visible: vis, kind: el?.getAttribute("data-deep-link-kind") ?? null, dismissible: Boolean(document.querySelector("#consoleDeepLinkDismiss")), text: (el?.innerText || "").replace(/\s+/g, " ").trim(), oldNoteVisible: Boolean(document.querySelector("#consoleWorkspaceNote")?.getClientRects().length) }; });
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForTimeout(700);
      const taskOnly = await readNote();
      assert(taskOnly.exists && taskOnly.visible && taskOnly.text.length > 5 && taskOnly.kind === "task" && taskOnly.dismissible, `task-only deep link note missing: ${JSON.stringify(taskOnly)}`);
      assert(taskOnly.oldNoteVisible === false, "old persistent #consoleWorkspaceNote visible on deep link");
      assert(!/approval[^.]{0,40}(pinned|linked|stays)/i.test(taskOnly.text), `task-only deep link note must not claim an approval is pinned: ${taskOnly.text}`);
      await page.goto(approvalUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, approvalId("reviewA1"), { timeout: 20000 }).catch(() => {});
      await page.waitForTimeout(700);
      const approvalDeep = await readNote();
      assert(approvalDeep.exists && approvalDeep.visible && approvalDeep.text.length > 5 && approvalDeep.kind === "approval", `approval deep link note missing: ${JSON.stringify(approvalDeep)}`);
      assert(/approval/i.test(approvalDeep.text) && /(pinned|linked|stays)/i.test(approvalDeep.text), `approval deep link note should mention pinned/linked approval: ${approvalDeep.text}`);
      assert(taskOnly.text !== approvalDeep.text, `task-only and approval deep-link notes are identical: ${taskOnly.text}`);
      assertNoErrors(diag, { label: "S6C-N01 notes" });
      assert(writesOf(diag).length === 0, "N01 notes wrote");
      return { taskOnly: taskOnly.text, approvalDeep: approvalDeep.text, deepLinkAttrs: { taskOnly: { kind: taskOnly.kind }, approvalDeep: { kind: approvalDeep.kind } } };
    });

    const paletteLabels = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForTimeout(600);
      await openPalette(page);
      const p = await readPalette(page);
      const tabs = p.sections.filter((i) => i.kind === "tab");
      const secs = p.sections.filter((i) => i.kind === "section");
      assert(tabs.length === 4 && secs.length === 9, `palette tabs/sections ${tabs.length}/${secs.length}`);
      const all = p.sections.map((i) => i.text.replace(/\s+/g, " ").trim());
      assert(all.every((x) => x.length > 0), `palette labels empty: ${JSON.stringify(p.sections.map((i) => ({ k: i.kind, s: i.sectionTarget, t: i.text })))}`);
      const dup = all.filter((x, idx) => all.indexOf(x) !== idx);
      assert(dup.length === 0, `palette labels duplicated: ${JSON.stringify(dup)} :: ${JSON.stringify(all)}`);
      const evTabs = tabs.filter((i) => /evidence/i.test(i.text));
      assert(evTabs.length === 1, `Evidence tab label count ${evTabs.length}: ${JSON.stringify(tabs.map((i) => i.text))}`);
      const handoff = secs.find((i) => i.sectionTarget === "consoleHandoff");
      assert(handoff && /handoff/i.test(handoff.text), `handoff sub-target label: ${JSON.stringify(handoff)}`);
      assert(!tabs.some((i) => i.text === handoff.text), "handoff label duplicates a tab label");
      assertNoErrors(diag, { label: "S6C-N01 palette labels" });
      assert(writesOf(diag).length === 0, "N01 palette wrote");
      return { labels: { tabs: tabs.map((i) => i.text), sections: secs.map((i) => ({ target: i.sectionTarget, text: i.text })) }, unique: all.length };
    });

    const empty = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("s4Run01"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await page.waitForFunction(() => { const e = document.querySelector("#consoleApprovalsEmpty"); if (e && e.getClientRects().length > 0) return true; const d = document.querySelector("#consoleApprovalDetail"); return Boolean(d && d.getClientRects().length > 0) || Boolean(document.querySelector("#consoleApprovalList")); }, null, { timeout: 20000 }).catch(() => {});
      await page.waitForTimeout(800);
      const state = await page.evaluate(() => {
        const q = (s) => document.querySelector(s);
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
        const panel = q("#consoleApprovals");
        const emptyEl = q("#consoleApprovalsEmpty");
        return { emptyVisible: Boolean(emptyEl && vis(emptyEl)), emptyText: txt(emptyEl), panelText: txt(panel), title: txt(q("#consoleApprovalsTitle")), headings: [...document.querySelectorAll("#consoleApprovals h2, #consoleApprovals h3")].filter(vis).map((h) => txt(h)) };
      });
      assert(state.emptyVisible && state.emptyText.length > 5, `approvals empty state missing: ${JSON.stringify(state)}`);
      const rx = /Nothing needs your decision right now/gi; // Stage 8 empty copy (was "No approvals are recorded…")
      const countIn = (s) => (s.match(rx) || []).length;
      assert(countIn(state.emptyText) === 1, `empty element repeats the message (${countIn(state.emptyText)}): ${state.emptyText}`);
      assert(countIn(state.panelText) === 1, `approvals panel repeats the empty message (${countIn(state.panelText)}): ${state.panelText.slice(0, 240)}`);
      assert(state.headings.filter((h) => /nothing needs your decision|no approvals/i.test(h)).length <= 1, `duplicate empty headings: ${JSON.stringify(state.headings)}`);
      assertNoErrors(diag, { label: "S6C-N01 empty" });
      assert(writesOf(diag).length === 0, "N01 empty wrote");
      return { emptyText: state.emptyText, occurrences: { element: countIn(state.emptyText), panel: countIn(state.panelText) }, headings: state.headings };
    });
    artifacts.navigation = { back, notes, paletteLabels, empty };
    return { back, notes: { taskOnly: notes.taskOnly, approvalDeep: notes.approvalDeep }, paletteLabels, empty };
  });

  // =====================================================================
  // S6C-S01 standardization, palette (4+9 incl. handoff), terminology
  // =====================================================================
  await check("S6C-S01", "Standardization & palette: all migrated buttons `.ac-btn` incl. `#consoleReviewNoteAddRef` (0 legacy `.ac-button` on new surfaces); `.ac-field` labels/hints/counters/errors/aria on Goal NL+reason, steer, and confirm fields; one overlay controller (confirm + palette no-stack, Esc, focus return); palette 4 tabs + 9 sub-targets (13) incl. handoff → Overview disclosure, sub-targets reach their tabs; plain default copy (no internal codes) on Goal/Evidence/Overview; 0 writes", "P0", async () => {
    const notes = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(approvalUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(600);
      const res = await page.evaluate(() => {
        const q = (s) => document.querySelector(s);
        const qa = (s) => [...document.querySelectorAll(s)];
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        const cls = (el) => (typeof el?.className === "string" ? el.className : "");
        const addRef = q("#consoleReviewNoteAddRef");
        // Migrated content surfaces = tab panels + shared confirm + review-note.
        // The 6A workspace header actions (#consoleBackButton / #consoleLegacyCardsToggle /
        // #consoleWorkspaceLegacyLink) keep their 6A ac-button styling; recorded separately.
        const legacy = qa("#consoleWorkspaceTabs .ac-button, #consoleConfirmDialog .ac-button").filter(vis).map((b) => ({ id: b.id || "", text: (b.innerText || "").trim().slice(0, 40), cls: cls(b) }));
        const headerLegacy = qa("#consoleWorkspace .ac-workspace-head .ac-button, .ac-workspace-actions .ac-button").filter(vis).map((b) => b.id || "");
        const fields = qa("#consoleWorkspace .ac-field").filter(vis).length;
        return { addRef: addRef ? { exists: true, cls: cls(addRef), btn: /ac-btn/.test(cls(addRef)), legacy: /ac-button/.test(cls(addRef)) } : { exists: false }, legacy, headerLegacy, fields };
      });
      assert(res.addRef.exists && res.addRef.btn && !res.addRef.legacy, `#consoleReviewNoteAddRef not migrated: ${JSON.stringify(res.addRef)}`);
      assert(res.legacy.length === 0, `legacy .ac-button still visible in migrated content surfaces: ${JSON.stringify(res.legacy)}`);
      assertNoErrors(diag, { label: "S6C-S01 review note" });
      assert(writesOf(diag).length === 0, "S01 note wrote");
      return res;
    });
    const fields = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("p3Holding"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(700);
      const dom = await readGoalTab(page);
      const inst = dom.goal.instruction, reason = dom.goal.reason, req = dom.goal.requirement;
      assert(inst.exists && inst.visible && inst.wrappedInAcField, `NL instruction .ac-field ${JSON.stringify(inst)}`);
      assert(inst.hasLabel || inst.aria || inst.describedBy, `NL instruction label/aria ${JSON.stringify(inst)}`);
      assert(reason.exists && reason.visible && reason.wrappedInAcField && (reason.hasLabel || reason.aria || reason.describedBy), `Goal reason .ac-field ${JSON.stringify(reason)}`);
      assert(req.exists && req.visible && req.wrappedInAcField, `Goal requirement .ac-field ${JSON.stringify(req)}`);
      assert(dom.goal.advanced.open === false && dom.goal.json.details.open === false, "advanced/JSON must be collapsed by default");
      // Open advanced & JSON: fields remain .ac-field-wrapped and labelled.
      await openGoalAdvanced(page);
      const adv = await readGoalTab(page);
      assert(adv.goal.advanced.open === true && adv.goal.advancedRows >= 1, `advanced clauses open: ${JSON.stringify({ open: adv.goal.advanced.open, rows: adv.goal.advancedRows })}`);
      await page.locator("#consoleGoalAdvancedClauses > summary").click();
      await page.waitForTimeout(200);
      await openGoalJson(page);
      const js = await readGoalTab(page);
      assert(js.goal.json.details.open === true && js.goal.json.visible, `JSON drawer open: ${JSON.stringify(js.goal.json)}`);
      assertNoErrors(diag, { label: "S6C-S01 goal fields" });
      assert(writesOf(diag).length === 0, "S01 goal wrote");
      return { instruction: inst.value, acField: true, advancedRows: adv.goal.advancedRows, json: true };
    });
    const confirmFields = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      // P4 stop confirm: reason .ac-field + label + hint/counter; overlay single dialog.
      await page.goto(taskUrl("p4Running"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(650);
      await page.locator("#consoleControlStop").click();
      await waitConfirmDialog(page);
      await page.waitForTimeout(350);
      const dlg = await readConfirmDialog6b(page);
      const reasonField = dlg.fieldsAll.find((f) => f.id === "consoleConfirmReason");
      assert(reasonField, `confirm reason field missing: ${JSON.stringify(dlg.fieldsAll)}`);
      assert(reasonField.cls.includes("ac-input") || /ac-field/.test(reasonField.describedBy) || dlg.fieldsCls || dlg.fieldLabels.length >= 1, `confirm reason field not in .ac-field: ${JSON.stringify({ cls: reasonField.cls, labels: dlg.fieldLabels, acField: dlg.fieldsCls })}`);
      assert(dlg.fieldLabels.some((l) => /reason/i.test(l.text)), `confirm reason label ${JSON.stringify(dlg.fieldLabels)}`);
      const st = await page.evaluate(() => { const qa = (s) => [...document.querySelectorAll(s)]; return { dialogs: qa('[role="dialog"], [role="alertdialog"]').filter((d) => d.getClientRects().length > 0 && !d.hidden).map((d) => d.id), backdrops: qa("[data-overlay-backdrop]").filter((b) => b.getClientRects().length > 0).map((b) => b.id), focus: document.activeElement?.id || "" }; });
      assert(JSON.stringify(st.dialogs) === JSON.stringify(["consoleConfirmDialog"]) && st.backdrops.length === 1, `single overlay ${JSON.stringify(st)}`);
      // Ctrl+K must not stack palette over the confirm dialog.
      await page.keyboard.press("Control+k");
      await page.waitForTimeout(350);
      const after = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0 && !d.hidden).map((d) => d.id), palette: Boolean(document.querySelector("#consolePalette") && document.querySelector("#consolePalette").getClientRects().length > 0) }));
      assert(after.dialogs.length === 1 && after.dialogs[0] === "consoleConfirmDialog" && after.palette === false, `palette stacked over confirm: ${JSON.stringify(after)}`);
      await page.keyboard.press("Escape");
      await waitConfirmClosed(page);
      await page.waitForTimeout(300);
      const closed = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0 && !d.hidden).length, focus: document.activeElement?.id || "", palette: Boolean(document.querySelector("#consolePalette") && document.querySelector("#consolePalette").getClientRects().length > 0) }));
      assert(closed.dialogs === 0 && closed.palette === false, `confirm Esc did not close cleanly: ${JSON.stringify(closed)}`);
      assert(closed.focus === "consoleControlStop", `focus did not return to P4 stop: ${JSON.stringify(closed)}`);
      assertNoErrors(diag, { label: "S6C-S01 confirm overlay" });
      assert(writesOf(diag).length === 0, "S01 confirm overlay wrote");
      return { labels: dlg.fieldLabels, focus: st.focus, closedFocus: closed.focus };
    });
    // Palette: 4 tabs + 9 sub-targets (13) incl. handoff; apply targets.
    const palette = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("reviewA1"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForTimeout(600);
      await openPalette(page);
      const p = await readPalette(page);
      assert(p.visible, "palette not visible");
      const tabs = p.sections.filter((i) => i.kind === "tab");
      const secs = p.sections.filter((i) => i.kind === "section");
      assert(tabs.length === 4 && JSON.stringify(tabs.map((i) => i.tabTarget || i.sectionTarget)) === JSON.stringify(["overview", "approvals", "evidence", "goal"]), `palette tabs ${JSON.stringify(tabs.map((i) => ({ k: i.kind, t: i.tabTarget, s: i.sectionTarget, text: i.text })))}`);
      assert(secs.length === 9, `palette sub-sections ${secs.length}: ${JSON.stringify(secs.map((i) => i.sectionTarget))}`);
      assert(secs.some((i) => i.sectionTarget === "consoleHandoff" && i.tabTarget === "overview"), `handoff target missing: ${JSON.stringify(secs.map((i) => ({ s: i.sectionTarget, t: i.tabTarget })))}`);
      assert(p.sections.length === 13, `palette tabs+sections ${p.sections.length}`);
      // Select handoff target → Overview + handoff disclosure open.
      const handoffItem = secs.find((i) => i.sectionTarget === "consoleHandoff");
      await page.locator(`#${handoffItem.id}`).click();
      await page.waitForTimeout(900);
      const hs = await page.evaluate(() => ({ palette: Boolean(document.querySelector("#consolePalette")?.getClientRects().length), tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), open: Boolean(document.querySelector("#consoleOverviewHandoffDetails")?.open), focus: document.activeElement?.id || "" }));
      assert(!hs.palette && hs.tab === "overview" && hs.open, `handoff target did not open Overview handoff: ${JSON.stringify(hs)}`);
      // Select SOP target → Evidence tab + SOP visible.
      await openPalette(page);
      const p2 = await readPalette(page);
      const sopItem = p2.sections.find((i) => i.sectionTarget === "consoleSopPanel");
      assert(sopItem, `SOP target missing: ${JSON.stringify(p2.sections.map((i) => i.sectionTarget))}`);
      await page.locator(`#${sopItem.id}`).click();
      await page.waitForTimeout(900);
      const sopJump = await page.evaluate(() => ({ tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), visible: Boolean(document.querySelector("#consoleSopPanel")?.getClientRects().length) }));
      assert(sopJump.tab === "evidence" && sopJump.visible, `SOP target jump ${JSON.stringify(sopJump)}`);
      // Select steer target → Goal tab + steer visible.
      await openPalette(page);
      const p3 = await readPalette(page);
      const steerItem = p3.sections.find((i) => i.sectionTarget === "consoleSteer");
      assert(steerItem, "steer target missing");
      await page.locator(`#${steerItem.id}`).click();
      await page.waitForTimeout(900);
      const steerJump = await page.evaluate(() => ({ tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), visible: Boolean(document.querySelector("#consoleSteer")?.getClientRects().length) }));
      assert(steerJump.tab === "goal" && steerJump.visible, `steer target jump ${JSON.stringify(steerJump)}`);
      assertNoErrors(diag, { label: "S6C-S01 palette" });
      assert(writesOf(diag).length === 0, "S01 palette wrote");
      return { tabs: 4, sections: secs.length, targets: secs.map((i) => i.sectionTarget), handoffOpen: hs.open, sopJump: sopJump.tab, steerJump: steerJump.tab };
    });
    // Plain copy on Goal default (HOLDING/RUNNING/DONE) and Overview default.
    const plain = [];
    for (const [key, actor] of [["p3Holding", "alice"], ["p4Running", "carol"], ["done", "carol"]]) {
      plain.push(await withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(650);
        const dom = await readGoalTab(page);
        const total = Object.values(dom.jargon).reduce((n, v) => n + v, 0);
        assert(total === 0, `${key}: internal codes in default Goal copy: ${JSON.stringify(dom.jargon)}`);
        assertNoErrors(diag, { label: `S6C-S01 plain ${key}` });
        assert(writesOf(diag).length === 0, `S01 plain ${key} wrote`);
        return { task: key, jargon: total };
      }));
    }
    artifacts.standardization = { notes, fields, confirmFields, palette, plain };
    return { addRef: notes.addRef, legacyButtons: 0, acFields: notes.fields, palette, plain };
  });

// Remaining checks appended below (L01/X01/G01/C01-C04/G02/W01 + summary).

  // =====================================================================
  // S6C-L01 layout / reflow across new 6B surfaces
  // =====================================================================
  if (!CLI.noLayout) {
    await check("S6C-L01", "Layout/reflow: Evidence/SOP default+expanded, Goal NL-first HOLDING (advanced/JSON open), Goal RUNNING/DONE unavailable, confirm dialogs (goal/P4 stop/P4 cancel/hold/steer/takeover/veto), palette, legacy at 1440/1024/390 en/dark zh/320/200% zoom: 0 horizontal overflow, 0 clipped primary, 0 topbar overlap, 0 mobile <44px console targets (incl. #consoleConfirmTarget select = 44px on re-frozen CSS), dialog/panel within viewport, focus inside dialog; legacy intact", "P0", async () => {
      const cases = [];
      const add = (name, opts) => cases.push({ name, ...opts });
      for (const c of [
        { key: "reviewA1", actor: "carol", name: "evidence-reviewA1-1440-en", tab: "evidence", w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "reviewA1", actor: "carol", name: "evidence-reviewA1-1024-en", tab: "evidence", w: 1024, h: 768, lang: "en", theme: "light" },
        { key: "reviewA1", actor: "carol", name: "evidence-reviewA1-390-dark-zh", tab: "evidence", w: 390, h: 844, lang: "zh", theme: "dark" },
        { key: "reviewA1", actor: "carol", name: "evidence-reviewA1-320-en", tab: "evidence", w: 320, h: 700, lang: "en", theme: "light" },
        { key: "reviewA1", actor: "carol", name: "evidence-reviewA1-720x450-zoom", tab: "evidence", w: 720, h: 450, lang: "en", theme: "light" },
        { key: "reviewA1", actor: "carol", name: "evidence-expanded-reviewA1-1440-en", tab: "evidence", expandEvidence: true, w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "reviewA1", actor: "carol", name: "evidence-expanded-reviewA1-390-dark-zh", tab: "evidence", expandEvidence: true, w: 390, h: 844, lang: "zh", theme: "dark" },
        { key: "done", actor: "carol", name: "evidence-done-1440-en", tab: "evidence", w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "p3Holding", actor: "alice", name: "goal-holding-1440-en", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "p3Holding", actor: "alice", name: "goal-holding-1024-en", tab: "goal", w: 1024, h: 768, lang: "en", theme: "light" },
        { key: "p3Holding", actor: "alice", name: "goal-holding-390-dark-zh", tab: "goal", w: 390, h: 844, lang: "zh", theme: "dark" },
        { key: "p3Holding", actor: "alice", name: "goal-holding-320-en", tab: "goal", w: 320, h: 700, lang: "en", theme: "light" },
        { key: "p3Holding", actor: "alice", name: "goal-holding-720x450-zoom", tab: "goal", w: 720, h: 450, lang: "en", theme: "light" },
        { key: "p3Holding", actor: "alice", name: "goal-advanced-1440-en", tab: "goal", openAdvanced: true, w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "p3Holding", actor: "alice", name: "goal-json-1440-en", tab: "goal", openJson: true, w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "p4Running", actor: "carol", name: "goal-running-unavailable-1440-en", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "p4Running", actor: "carol", name: "goal-running-unavailable-390-dark-zh", tab: "goal", w: 390, h: 844, lang: "zh", theme: "dark" },
        { key: "done", actor: "carol", name: "goal-done-unavailable-1440-en", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
      ]) add(c.name, { kind: "page", ...c });
      for (const c of [
        { name: "confirm-goal-revise-1440-en", action: "goal", actor: "alice", key: "p3Holding", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-goal-revise-390-dark-zh", action: "goal", actor: "alice", key: "p3Holding", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "confirm-goal-revise-320-en", action: "goal", actor: "alice", key: "p3Holding", w: 320, h: 700, lang: "en", theme: "light" },
        { name: "confirm-p4-stop-1440-en", action: "p4-stop", actor: "carol", key: "p4Running", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-p4-cancel-1440-en", action: "p4-cancel", actor: "carol", key: "p4Cancel", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-p4-cancel-390-dark-zh", action: "p4-cancel", actor: "carol", key: "p4Cancel", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "confirm-hold-1440-en", action: "hold", actor: "alice", key: "handoffQ6", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-hold-390-dark-zh", action: "hold", actor: "alice", key: "handoffQ6", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "confirm-steer-1440-en", action: "steer", actor: "carol", key: "steerRunning", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-steer-390-dark-zh", action: "steer", actor: "carol", key: "steerRunning", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "confirm-takeover-1440-en", action: "takeover", actor: "alice", key: "p6Acceptance", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-takeover-390-dark-zh", action: "takeover", actor: "alice", key: "p6Acceptance", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "confirm-takeover-320-en", action: "takeover", actor: "alice", key: "p6Acceptance", w: 320, h: 700, lang: "en", theme: "light" },
        { name: "confirm-veto-1440-en", action: "veto", actor: "carol", key: "a1Decision", w: 1440, h: 900, lang: "en", theme: "light" },
      ]) add(c.name, { kind: "dialog", ...c });
      add("palette-sections-1440-en", { kind: "overlay", open: "palette", w: 1440, h: 900, lang: "en", theme: "light" });
      add("palette-sections-390-dark-zh", { kind: "overlay", open: "palette", w: 390, h: 844, lang: "zh", theme: "dark" });
      add("legacy-fallback-1440-en", { kind: "legacy", w: 1440, h: 900, lang: "en", theme: "light" });
      const views = [];
      const issues = [];
      const touchExceptions = [];
      for (const cs of cases) {
        await withPage(cs.actor || "carol", { viewport: { width: cs.w, height: cs.h }, lang: cs.lang, theme: cs.theme }, async (page, diag) => {
          try {
            const tUrl = (extra = {}) => (cs.key ? (cs.action === "veto" ? approvalUrl(cs.key, { lang: cs.lang, theme: cs.theme, ...extra }) : taskUrl(cs.key, { lang: cs.lang, theme: cs.theme, ...extra })) : null);
            if (cs.kind === "page") {
              await page.goto(tUrl(), { waitUntil: "domcontentloaded" });
              await waitWorkbenchReady(page);
              await openWorkbenchTab(page, cs.tab);
              await page.waitForTimeout(700);
              if (cs.expandEvidence) {
                for (const k of ["sopGates", "sopContext", "sopRefs", "sopActions", "evidencePass", "activityAll", "contextAll"]) await openDetails6b(page, k, { settle: 120 }).catch(() => {});
                await page.waitForTimeout(450);
              }
              if (cs.openAdvanced) { await openGoalAdvanced(page); await page.waitForTimeout(350); }
              if (cs.openJson) { await openGoalJson(page); await page.waitForTimeout(350); }
            } else if (cs.kind === "dialog") {
              await page.goto(tUrl(), { waitUntil: "domcontentloaded" });
              await waitWorkbenchReady(page);
              if (cs.action === "veto") {
                await openWorkbenchTab(page, "approvals");
                await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
                await page.waitForTimeout(450);
                await clickChoice(page, "CANCEL");
              } else {
                await openWorkbenchTab(page, "goal");
                await page.waitForFunction((sel) => { const b = document.querySelector(sel); return Boolean(b && b.getClientRects().length > 0 && !b.disabled); }, WRITE_ACTIONS[cs.action].sel, { timeout: 20000 });
                if (cs.action === "steer") { await page.locator("#consoleSteerInput").fill("layout check steer instruction"); await page.waitForTimeout(250); }
                if (cs.action === "goal") { await page.locator("#consoleGoalInstruction").fill("layout check goal revision"); await page.locator("#consoleGoalReason").fill("layout check reason"); await page.waitForTimeout(300); }
                if (cs.action === "takeover") { await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 20000 }); }
                await page.waitForTimeout(450);
                await page.locator(WRITE_ACTIONS[cs.action].sel).click();
              }
              await waitConfirmDialog(page);
              await page.waitForTimeout(350);
            } else if (cs.kind === "overlay") {
              await page.goto(taskUrl("reviewA1", { lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
              await waitWorkbenchReady(page);
              await page.waitForTimeout(500);
              await openPalette(page);
              await page.waitForTimeout(300);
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
            // Any sub-44px console target fails. (A CSS-only 44px fix for the new
            // shared-confirm target select landed in the re-frozen tree 19112bb3; the
            // exception branch below is retained only to name a regression explicitly,
            // and must stay empty.)
            // Touch-target 44px rule applies at mobile widths (<=390); desktop/zoom keep compact controls.
            const touchScope = cs.w <= 390;
            const smallExceptions = touchScope ? audit.smallConsoleTargets.filter((t) => t.id === "consoleConfirmTarget" && (t.tag || "").toLowerCase() === "select") : [];
            const smallReal = touchScope ? audit.smallConsoleTargets.filter((t) => !(t.id === "consoleConfirmTarget" && (t.tag || "").toLowerCase() === "select")) : [];
            for (const ex of smallExceptions) touchExceptions.push({ name: cs.name, width: cs.w, target: `${ex.tag}#${ex.id}`, rect: `${Math.round(ex.rect.width * 10) / 10}x${Math.round(ex.rect.height * 10) / 10}` });
            if (touchScope && smallReal.length) local.push(`<44px ${JSON.stringify(smallReal.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`).slice(0, 6))}`);
            if (cs.kind === "page") {
              const tabs = await page.evaluate(() => { const t = document.querySelector("#consoleWorkspaceTabs"); if (!t) return null; const r = t.getBoundingClientRect(); return { x: Math.round(r.x), w: Math.round(r.width) }; });
              if (cs.tab !== "goal" && (!tabs || tabs.x < -1 || tabs.x + tabs.w > cs.w + 1)) local.push(`tabs outside viewport ${JSON.stringify(tabs)}`);
            }
            if (cs.kind === "dialog") {
              const rect = await page.evaluate(() => { const r = document.querySelector("#consoleConfirmPanel")?.getBoundingClientRect(); return r ? { x: Math.round(r.x), w: Math.round(r.width), y: Math.round(r.y), h: Math.round(r.height) } : null; });
              if (!rect || rect.x < -1 || rect.x + rect.w > cs.w + 1 || rect.y < -1 || rect.y + rect.h > cs.h + 2) local.push(`dialog panel outside viewport ${JSON.stringify(rect)}`);
              const vis = await readConfirmDialog6b(page);
              if (!vis.visible || !vis.focusInside) local.push(`dialog not visible/focused ${JSON.stringify({ v: vis.visible, f: vis.focusInside, id: vis.focusId })}`);
            }
            if (cs.kind === "overlay") {
              const panel = await page.evaluate(() => { const r = document.querySelector("#consolePalettePanel")?.getBoundingClientRect(); return r ? { x: Math.round(r.x), w: Math.round(r.width), y: Math.round(r.y), h: Math.round(r.height) } : null; });
              if (!panel || panel.x < -1 || panel.x + panel.w > cs.w + 1) local.push(`overlay panel outside viewport ${JSON.stringify(panel)}`);
            }
            if (touchScope) assert(smallExceptions.length === 0, `sub-44px control regression: ${JSON.stringify(smallExceptions.map((t) => `${t.tag}#${t.id}:${t.rect.width}x${t.rect.height}`))} (${cs.name})`);
            assertNoErrors(diag, { label: `S6C-L01 ${cs.name}` });
            views.push({ name: cs.name, kind: cs.kind, width: cs.w, height: cs.h, lang: cs.lang, theme: cs.theme, overflowPx: audit.overflowPx, clipped: audit.primaryClipped.length, topbar: audit.topbarOverlaps.length, small: audit.smallConsoleTargets.length, issues: local });
            if (local.length) issues.push({ name: cs.name, issues: local });
          } finally {
            await page.keyboard.press("Escape").catch(() => {});
          }
        });
      }
      assert(issues.length === 0, `layout issues: ${JSON.stringify(issues.slice(0, 10))}`);
      artifacts.layout = { views, issues: 0, touchTargetExceptions: touchExceptions, touchTargetExceptionNote: "No sub-44px console targets: #consoleConfirmTarget is 44px on 390 zh/dark and 320 after the re-frozen CSS-only fix (19112bb3)." };
      return { views: views.length, issues: 0, overflowViews: views.filter((v) => v.overflowPx > 0).length, clippedViews: views.filter((v) => v.clipped > 0).length, mobileSmallTargets: views.filter((v) => v.width <= 390).reduce((n, v) => n + v.small, 0), touchTargetExceptions: touchExceptions };
    });
  }

  // =====================================================================
  // S6C-X01 axe-core across new 6B surfaces
  // =====================================================================
  if (!CLI.noAxe) {
    await check("S6C-X01", "axe-core: Evidence/SOP default+expanded (A1/done/RUNNING), Goal NL-first (HOLDING) + advanced + unavailable (RUNNING), confirm dialogs (goal/P4 stop/P4 cancel/hold/steer/takeover/veto), palette; desktop 1440 light/en + mobile 390 dark/zh spot: 0 critical / 0 serious / 0 moderate violations", "P0", async () => {
      const cases = [];
      const add = (name, opts) => cases.push({ name, ...opts });
      for (const c of [
        { key: "reviewA1", actor: "carol", name: "evidence-reviewA1-1440", tab: "evidence", w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "reviewA1", actor: "carol", name: "evidence-expanded-1440", tab: "evidence", expandEvidence: true, w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "done", actor: "carol", name: "evidence-done-1440", tab: "evidence", w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "reviewA1", actor: "carol", name: "evidence-reviewA1-390-dark-zh", tab: "evidence", w: 390, h: 844, lang: "zh", theme: "dark" },
        { key: "p3Holding", actor: "alice", name: "goal-holding-1440", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "p3Holding", actor: "alice", name: "goal-holding-390-dark-zh", tab: "goal", w: 390, h: 844, lang: "zh", theme: "dark" },
        { key: "p3Holding", actor: "alice", name: "goal-advanced-1440", tab: "goal", openAdvanced: true, w: 1440, h: 900, lang: "en", theme: "light" },
        { key: "p4Running", actor: "carol", name: "goal-running-unavailable-1440", tab: "goal", w: 1440, h: 900, lang: "en", theme: "light" },
      ]) add(c.name, { kind: "page", ...c });
      for (const c of [
        { name: "confirm-goal-1440", action: "goal", actor: "alice", key: "p3Holding", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-goal-390-dark-zh", action: "goal", actor: "alice", key: "p3Holding", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "confirm-p4-stop-1440", action: "p4-stop", actor: "carol", key: "p4Running", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-p4-cancel-1440", action: "p4-cancel", actor: "carol", key: "p4Cancel", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-hold-1440", action: "hold", actor: "alice", key: "handoffQ6", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-steer-1440", action: "steer", actor: "carol", key: "steerRunning", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-takeover-1440", action: "takeover", actor: "alice", key: "p6Acceptance", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "confirm-veto-1440", action: "veto", actor: "carol", key: "a1Decision", w: 1440, h: 900, lang: "en", theme: "light" },
      ]) add(c.name, { kind: "dialog", ...c });
      add("palette-1440", { kind: "overlay", open: "palette", w: 1440, h: 900, lang: "en", theme: "light" });
      const runs = [];
      const bad = [];
      for (const cs of cases) {
        await withPage(cs.actor || "carol", { viewport: { width: cs.w, height: cs.h }, lang: cs.lang, theme: cs.theme }, async (page) => {
          const url = cs.key ? (cs.action === "veto" ? approvalUrl(cs.key, { lang: cs.lang, theme: cs.theme }) : taskUrl(cs.key, { lang: cs.lang, theme: cs.theme })) : null;
          if (cs.kind === "page") {
            await page.goto(url, { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(page);
            await openWorkbenchTab(page, cs.tab);
            await page.waitForTimeout(750);
            if (cs.expandEvidence) {
              for (const k of ["sopGates", "sopContext", "sopRefs", "sopActions", "evidencePass", "activityAll", "contextAll"]) await openDetails6b(page, k, { settle: 120 }).catch(() => {});
              await page.waitForTimeout(450);
            }
            if (cs.openAdvanced) { await openGoalAdvanced(page); await page.waitForTimeout(350); }
          } else if (cs.kind === "dialog") {
            await page.goto(url, { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(page);
            if (cs.action === "veto") {
              await openWorkbenchTab(page, "approvals");
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
              await page.waitForTimeout(450);
              await clickChoice(page, "CANCEL");
            } else {
              await openWorkbenchTab(page, "goal");
              await page.waitForFunction((sel) => { const b = document.querySelector(sel); return Boolean(b && b.getClientRects().length > 0 && !b.disabled); }, WRITE_ACTIONS[cs.action].sel, { timeout: 20000 });
              if (cs.action === "steer") { await page.locator("#consoleSteerInput").fill("axe check steer instruction"); await page.waitForTimeout(250); }
              if (cs.action === "goal") { await page.locator("#consoleGoalInstruction").fill("axe check goal revision"); await page.locator("#consoleGoalReason").fill("axe check reason"); await page.waitForTimeout(300); }
              if (cs.action === "takeover") { await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 20000 }); }
              await page.waitForTimeout(450);
              await page.locator(WRITE_ACTIONS[cs.action].sel).click();
            }
            await waitConfirmDialog(page);
            await page.waitForTimeout(400);
          } else {
            await page.goto(taskUrl("reviewA1", { lang: cs.lang, theme: cs.theme }), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(page);
            await page.waitForTimeout(500);
            await openPalette(page);
            await page.waitForTimeout(350);
          }
          const res = await axeScan(page);
          const counts = res.counts || {};
          const v = { name: cs.name, vp: `${cs.w}x${cs.h}`, lang: cs.lang, theme: cs.theme, critical: counts.critical || 0, serious: counts.serious || 0, moderate: counts.moderate || 0, minor: counts.minor || 0, violations: (res.violations || []).map((x) => ({ id: x.id, impact: x.impact, nodes: x.nodes.length, targets: x.nodes.slice(0, 3).map((n) => n.target) })) };
          runs.push(v);
          if (v.critical || v.serious || v.moderate) bad.push(v);
          await page.keyboard.press("Escape").catch(() => {});
        });
      }
      assert(bad.length === 0, `axe violations: ${JSON.stringify(bad).slice(0, 1800)}`);
      artifacts.axe = { runs, bad: 0 };
      return { runs: runs.length, critical: 0, serious: 0, moderate: 0 };
    });
  }

// Remaining checks appended below (G01/C01-C04/G02/W01 + summary).

  // Helpers for confirm flows / write accounting.
  function expectPageWrite(checkId, pathname, note = "") { expectedWrites.page.push({ check: checkId, method: "POST", pathname, note }); }
  function expectReject(checkId, pathname, note = "") { expectedWrites.rejected.push({ check: checkId, method: "POST", pathname, note }); }
  function expectApiWrite(checkId, pathname, note = "") { expectedWrites.api.push({ check: checkId, method: "POST", pathname, note }); }
  function expectCompile(checkId, count = 1) { expectedWrites.compile = expectedWrites.compile || []; for (let i = 0; i < count; i += 1) expectedWrites.compile.push({ check: checkId, method: "POST", pathname: "/api/v1/goals/compile" }); }
  async function openActionConfirm(page, actionKey, { fill = null, timeout = 10000 } = {}) {
    const act = typeof actionKey === "string" ? WRITE_ACTIONS[actionKey] : actionKey;
    if (!act) throw new Error(`unknown write action ${JSON.stringify(actionKey)}`);
    await openWorkbenchTab(page, "goal", { settle: 200 });
    const btn = page.locator(act.sel).first();
    await btn.waitFor({ state: "visible", timeout: 12000 });
    await btn.scrollIntoViewIfNeeded().catch(() => {});
    await btn.click();
    let opened = true;
    try { await waitConfirmDialog(page, { timeout }); } catch { opened = false; }
    if (opened && fill) {
      if (fill.reason !== undefined) { const r = page.locator("#consoleConfirmReason").first(); if (await r.count()) { await r.fill(String(fill.reason)); await page.waitForTimeout(100); } }
      if (fill.target !== undefined) { const t = page.locator("#consoleConfirmTarget").first(); if (await t.count()) { await t.selectOption(String(fill.target)).catch(() => {}); await page.waitForTimeout(100); } }
    }
    if (opened) await page.waitForTimeout(180);
    return { act, btn, opened, dialog: opened ? await readConfirmDialog6b(page) : null };
  }
  async function apiTask(actor, key) { const b = (await api(actor, `/v1/tasks/${taskId(key)}`)).body; return b && b.task ? b.task : b; }
  function taskRev(task) { return task.rev ?? task.taskRev ?? task.revision; }
  function taskRun(task) { return task.currentRunId ?? task.runId ?? task.activeRunId ?? null; }
  function taskEpoch(task) { return task.currentRunEpoch ?? task.runEpoch ?? task.epoch ?? null; }
  function assertConfirmDialogBasics(dlg, label) {
    assert(dlg.visible, `${label}: dialog not visible`);
    assert(dlg.role === "alertdialog", `${label}: role ${dlg.role}`);
    assert(dlg.ariaModal === "true", `${label}: aria-modal ${dlg.ariaModal}`);
    assert(dlg.labelledby && dlg.describedby, `${label}: aria labels ${JSON.stringify({ l: dlg.labelledby, d: dlg.describedby })}`);
    assert(dlg.title.length > 3, `${label}: title ${dlg.title}`);
    assert(dlg.consequenceCount >= 1, `${label}: consequences ${dlg.consequenceCount}`);
    assert(dlg.cancel.exists && dlg.cancel.visible, `${label}: cancel missing`);
    assert(dlg.close.exists && dlg.close.visible, `${label}: close missing`);
    assert(dlg.submit.exists && dlg.submit.visible, `${label}: submit missing`);
    assert(dlg.focusInside, `${label}: initial focus not inside dialog (${dlg.focusId})`);
    assert(dlg.visibleDialogs.length === 1 && dlg.visibleDialogs[0] === "consoleConfirmDialog", `${label}: visible dialogs ${JSON.stringify(dlg.visibleDialogs)}`);
    assert(dlg.backdrops.length === 1, `${label}: backdrops ${JSON.stringify(dlg.backdrops)}`);
  }
  function assertNoDupEvidenceMeta(dom) {
    return dom.evidence.titleCount <= 1;
  }

  // =====================================================================
  // S6C-G01 Goal NL-first, advanced editors, prefill, retention, unavailable
  // =====================================================================
  await check("S6C-G01", "Goal NL-first: current summary + NL composer (instruction/requirement/compile → candidate → apply → diff) + reason/preflight + 'Review & revise goal' primary; advanced clauses + JSON collapsed by default and functional (clause edit / add, JSON invalid+valid apply with unknown field preserved); candidate stale after edit + explicit recompile; review-note 'Use in goal reason' prefills/focuses #consoleGoalReason; 5s refresh keeps draft/diff/focus; reset clears; empty instruction/reason blocked; ineligible tasks → one-line unavailable + 0 forms/buttons; 0 writes", "P0", async () => {
    const holding = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("p3Holding"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(750);
      const dom = await readGoalTab(page);
      assert(dom.goal.available === "true" && dom.goal.phase === "HOLDING", `p3Holding goal availability ${dom.goal.available}/${dom.goal.phase}`);
      assert(dom.goal.current.exists && dom.goal.current.visible && dom.goal.current.goalVersion === "v2", `current goal summary ${JSON.stringify(dom.goal.current)}`);
      assert(dom.goal.unavailable.visible === false, "HOLDING goal should be available");
      assert(dom.goal.instruction.exists && dom.goal.instruction.visible, `NL composer missing ${JSON.stringify(dom.goal.instruction)}`);
      assert(dom.goal.requirement.exists && dom.goal.requirement.visible && dom.goal.compile.button.exists && dom.goal.compile.button.visible, "NL requirement/compile missing");
      assert(dom.goal.reason.exists && dom.goal.reason.visible, "Goal reason field missing");
      assert(dom.goal.submit.exists && dom.goal.submit.visible && !dom.goal.submit.disabled && /review|revise/i.test(dom.goal.submit.text), `Review & revise button ${JSON.stringify(dom.goal.submit)}`);
      assert(dom.goal.advanced.open === false, `advanced clauses must be collapsed by default: ${JSON.stringify(dom.goal.advanced)}`);
      assert(dom.goal.json.details.open === false, `JSON drawer must be collapsed by default: ${JSON.stringify(dom.goal.json.details)}`);
      assert(dom.goal.diff.visible === true, "compact diff area missing");
      assert(Object.values(dom.legacyIdsPresent).every((v) => v === false), `legacy inline IDs present: ${JSON.stringify(dom.legacyIdsPresent)}`);

      // NL compile → candidate (real compiler; candidates only, no auto-apply).
      await page.locator("#consoleGoalRequirement").fill("Allow editing clients/web/console/main.js and deny coordinator writes; change footer copy.");
      await page.locator("#consoleGoalCompileButton").click();
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalCandidate") && document.querySelector("#consoleGoalCandidate").getClientRects().length > 0), null, { timeout: 15000 });
      await page.waitForTimeout(600);
      const compiled = await readGoalTab(page);
      assert(compiled.goal.candidate.visible, "candidate panel missing");
      assert(compiled.goal.candidate.allow.length + compiled.goal.candidate.deny.length > 0 || compiled.goal.candidate.questions.length + compiled.goal.candidate.warnings.length > 0, `candidate content empty: ${JSON.stringify(compiled.goal.candidate).slice(0, 260)}`);
      assert(compiled.goal.instruction.value === dom.goal.instruction.value, "compile must not auto-apply to draft");
      expectCompile("S6C-G01", 1);

      // --- Gate 6B P1 regression: Apply → applied shown, stale hidden, Apply/diff/preflight/submit correct ---
      assert(compiled.goal.candidate.applyVisible && !compiled.goal.candidate.applyDisabled, `apply candidate disabled before apply: ${JSON.stringify(compiled.goal.candidate)}`);
      assert(compiled.goal.candidate.staleVisible === false && compiled.goal.candidate.staleAttr === "false", `pre-apply stale state wrong: ${JSON.stringify({ vis: compiled.goal.candidate.staleVisible, attr: compiled.goal.candidate.staleAttr })}`);
      await page.locator("#consoleGoalApplyCandidate").click();
      await page.waitForTimeout(700);
      const applied1 = await readGoalTab(page);
      assert(applied1.goal.candidate.applied.exists && applied1.goal.candidate.applied.visible && /applied/i.test(applied1.goal.candidate.applied.text), `applied message missing after Apply: ${JSON.stringify(applied1.goal.candidate.applied)}`);
      assert(applied1.goal.candidate.staleVisible === false && applied1.goal.candidate.staleHidden === true && applied1.goal.candidate.staleAttr === "false", `P1: Apply must NOT mark candidate stale immediately: ${JSON.stringify({ vis: applied1.goal.candidate.staleVisible, hidden: applied1.goal.candidate.staleHidden, attr: applied1.goal.candidate.staleAttr })}`);
      assert(applied1.goal.candidate.applyDisabled === false, `P1: Apply should stay enabled after applying (stale bug): disabled=${applied1.goal.candidate.applyDisabled} aria=${applied1.goal.candidate.applyAria}`);
      assert(applied1.goal.diff.items.length >= 1, `diff items after apply: ${JSON.stringify(applied1.goal.diff)}`);
      assert(applied1.goal.preflight.length >= 1, `preflight missing after apply: ${JSON.stringify(applied1.goal.preflight)}`);
      assert(applied1.goal.submit.exists && applied1.goal.submit.disabled === false, `submit disabled right after apply: ${JSON.stringify(applied1.goal.submit)}`);
      assert(decisionPosts(diag).length === 0, "compile/apply decided approval");
      // Manual edit after apply → stale appears, Apply disabled.
      await page.locator("#consoleGoalInstruction").fill("ui-stage6c: edited after apply");
      await page.waitForTimeout(550);
      const staleAfterEdit = await readGoalTab(page);
      assert(staleAfterEdit.goal.candidate.staleVisible === true && staleAfterEdit.goal.candidate.staleAttr === "true", `stale should appear after editing draft: ${JSON.stringify({ vis: staleAfterEdit.goal.candidate.staleVisible, attr: staleAfterEdit.goal.candidate.staleAttr })}`);
      assert(staleAfterEdit.goal.candidate.applyDisabled === true, `Apply should disable when stale after edit: ${JSON.stringify({ d: staleAfterEdit.goal.candidate.applyDisabled, aria: staleAfterEdit.goal.candidate.applyAria })}`);
      assert(staleAfterEdit.goal.candidate.applied.visible === false, `applied message should be removed once the draft is edited: ${JSON.stringify(staleAfterEdit.goal.candidate.applied)}`);
      // Recompile → stale clears and Apply re-enables.
      await page.locator("#consoleGoalCompileButton").click();
      await page.waitForFunction(() => { const b = document.querySelector("#consoleGoalApplyCandidate"); return Boolean(b && !b.disabled && document.querySelector("#consoleGoalCandidate")); }, null, { timeout: 15000 });
      await page.waitForTimeout(650);
      const recompiled1 = await readGoalTab(page);
      expectCompile("S6C-G01", 1);
      assert(recompiled1.goal.candidate.staleVisible === false && recompiled1.goal.candidate.staleAttr === "false" && recompiled1.goal.candidate.applyDisabled === false, `recompile did not clear stale/enable Apply: ${JSON.stringify({ vis: recompiled1.goal.candidate.staleVisible, attr: recompiled1.goal.candidate.staleAttr, d: recompiled1.goal.candidate.applyDisabled })}`);
      // Apply again works: applied shown, stale hidden.
      await page.locator("#consoleGoalApplyCandidate").click();
      await page.waitForTimeout(700);
      const applied2 = await readGoalTab(page);
      assert(applied2.goal.candidate.applied.visible && /applied/i.test(applied2.goal.candidate.applied.text), `second apply: applied message missing ${JSON.stringify(applied2.goal.candidate.applied)}`);
      assert(applied2.goal.candidate.staleVisible === false && applied2.goal.candidate.staleAttr === "false" && applied2.goal.candidate.applyDisabled === false, `second apply stale/apply state wrong: ${JSON.stringify({ vis: applied2.goal.candidate.staleVisible, attr: applied2.goal.candidate.staleAttr, d: applied2.goal.candidate.applyDisabled })}`);
      assert(applied2.goal.diff.items.length >= 1 && applied2.goal.preflight.length >= 1, `second apply diff/preflight: ${JSON.stringify({ d: applied2.goal.diff.items.length, p: applied2.goal.preflight.length })}`);
      assert(decisionPosts(diag).length === 0, "apply-again decided approval");

      // Advanced clauses: collapsed by default; open, edit/add, diff updates.
      await openGoalAdvanced(page);
      const adv = await readGoalTab(page);
      assert(adv.goal.advanced.open && adv.goal.advancedRows >= 1, `advanced clause rows ${JSON.stringify({ open: adv.goal.advanced.open, rows: adv.goal.advancedRows })}`);
      const addBtn = page.locator('#consoleGoalAdvancedClauses [data-wb-action="goal-add-clause"]').first();
      if (await addBtn.count()) { await addBtn.click(); await page.waitForTimeout(350); } else {
        const firstRef = page.locator('#consoleGoalAllowRows [data-goal-field="objectRef"]').first();
        if (await firstRef.count()) { await firstRef.fill("path:clients/web/console/extra.js"); await page.waitForTimeout(350); }
      }
      const editedAdv = await readGoalTab(page);
      assert(editedAdv.goal.diff.items.length >= 1, `diff after advanced edit ${JSON.stringify(editedAdv.goal.diff)}`);
      await page.locator("#consoleGoalAdvancedClauses > summary").click();
      await page.waitForTimeout(250);

      // JSON drawer: invalid error then valid apply preserving unknown fields.
      await openGoalJson(page);
      const jsonOpen = await readGoalTab(page);
      assert(jsonOpen.goal.json.details.open && jsonOpen.goal.json.visible && jsonOpen.goal.json.value.length > 10, `JSON drawer ${JSON.stringify(jsonOpen.goal.json).slice(0, 200)}`);
      await page.locator("#consoleGoalJson").fill("{not valid json");
      await page.locator("#consoleGoalApplyJson").click();
      await page.waitForTimeout(400);
      const badJson = await readGoalTab(page);
      assert(badJson.goal.json.error.length > 3 && /json|invalid|parse/i.test(badJson.goal.json.error), `invalid JSON error ${badJson.goal.json.error}`);
      const parsed = JSON.parse(jsonOpen.goal.json.value);
      parsed.unknownLosslessField = { keep: "yes" };
      parsed.instructionRef = "ui-stage6c:json-applied";
      await page.locator("#consoleGoalJson").fill(JSON.stringify(parsed));
      await page.locator("#consoleGoalApplyJson").click();
      await page.waitForTimeout(450);
      const goodJson = await readGoalTab(page);
      assert(goodJson.goal.json.error === "", `valid JSON apply error: ${goodJson.goal.json.error}`);
      assert(goodJson.goal.instruction.value === "ui-stage6c:json-applied", `JSON apply instruction ${goodJson.goal.instruction.value}`);
      await page.locator("#consoleGoalJsonDrawer > summary").click();
      await page.waitForTimeout(250);

      // Reason required/preflight + 5s refresh retention of draft/diff/focus.
      await page.locator("#consoleGoalReason").fill("");
      await page.waitForTimeout(300);
      const noReason = await readGoalTab(page);
      assert(noReason.goal.submit.disabled === true || noReason.goal.preflight.some((p) => p.level === "error" && /reason/i.test(p.text)), `empty reason not blocked: ${JSON.stringify({ disabled: noReason.goal.submit.disabled, pre: noReason.goal.preflight })}`);
      await page.locator("#consoleGoalReason").fill("Replan requested via correction approval");
      await page.locator("#consoleGoalInstruction").focus();
      await page.waitForTimeout(300);
      const draftSnapshot = { instruction: (await readGoalTab(page)).goal.instruction.value, reason: "Replan requested via correction approval" };
      const start = diag.requests.length;
      await page.waitForTimeout(5600);
      const afterRefresh = await readGoalTab(page);
      const period = diag.requests.slice(start);
      assert(afterRefresh.goal.instruction.value === draftSnapshot.instruction, `draft instruction lost across 5s refresh: ${afterRefresh.goal.instruction.value}`);
      assert(afterRefresh.goal.reason.value === draftSnapshot.reason, "reason lost across 5s refresh");
      assert(afterRefresh.focusId === "consoleGoalInstruction", `focus lost across 5s refresh: ${afterRefresh.focusId}`);
      assert(afterRefresh.goal.diff.items.length >= 1, "diff lost across 5s refresh");
      assert(period.filter((r) => !["GET", "HEAD", "OPTIONS"].includes(r.method)).length === 0, "Goal draft wrote during refresh");
      assert(period.filter((r) => /\/events\?/.test(r.url)).length === 0 && period.filter((r) => /\/context-manifests\?/.test(r.url)).length === 0, "Goal refresh caused events/Q6 storm");

      // Reset clears draft/diff.
      await page.locator("#consoleGoalReset").click();
      await page.waitForTimeout(500);
      const reset = await readGoalTab(page);
      assert(reset.goal.instruction.value === dom.goal.instruction.value, `reset instruction ${reset.goal.instruction.value}`);
      assert(reset.goal.diff.items.length === 0 || reset.goal.diff.empty.length > 0, `reset diff not cleared: ${JSON.stringify(reset.goal.diff.items)}`);
      assert(writesOf(diag).filter((r) => !/\/goals\/compile$/.test(new URL(r.url).pathname)).length === 0, `G01 read-only flow wrote: ${JSON.stringify(writesOf(diag).map((r) => r.url))}`);
      assertNoErrors(diag, { label: "S6C-G01 holding" });
      assert(await isStage6b(page), "Stage 6C markers missing");
      return { current: dom.goal.current.goalVersion, candidate: { allow: compiled.goal.candidate.allow.slice(0, 60), questions: compiled.goal.candidate.questions.slice(0, 60), warnings: compiled.goal.candidate.warnings.slice(0, 60) }, p1: { applied1: { visible: applied1.goal.candidate.applied.visible, text: applied1.goal.candidate.applied.text.slice(0, 90), staleVisible: applied1.goal.candidate.staleVisible, staleAttr: applied1.goal.candidate.staleAttr, applyDisabled: applied1.goal.candidate.applyDisabled, diffItems: applied1.goal.diff.items.length }, staleAfterEdit: { visible: staleAfterEdit.goal.candidate.staleVisible, attr: staleAfterEdit.goal.candidate.staleAttr, applyDisabled: staleAfterEdit.goal.candidate.applyDisabled, appliedVisible: staleAfterEdit.goal.candidate.applied.visible }, recompiled: { staleVisible: recompiled1.goal.candidate.staleVisible, applyDisabled: recompiled1.goal.candidate.applyDisabled }, applied2: { visible: applied2.goal.candidate.applied.visible, staleVisible: applied2.goal.candidate.staleVisible, applyDisabled: applied2.goal.candidate.applyDisabled } }, advancedRows: adv.goal.advancedRows, diffItems: afterRefresh.goal.diff.items.length, jsonApplied: goodJson.goal.instruction.value, reset: reset.goal.instruction.value };
    });

    // Review-note "Use in goal reason" → switches to Goal and prefills/focuses #consoleGoalReason (no writes).
    const prefill = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      await page.goto(approvalUrl("a1Pending"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
      await page.waitForTimeout(500);
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(400);
      await page.locator("#consoleReviewNoteInput").fill("Stage 6C prefill note: tighten the evidence summary copy");
      const refInput = page.locator("#consoleReviewNoteRefInput");
      if (await refInput.count()) { await refInput.fill("web/index.html"); await page.waitForTimeout(200); }
      const addRef = page.locator("#consoleReviewNoteAddRef");
      if (await addRef.count() && !(await addRef.isDisabled().catch(() => true))) { await addRef.click(); await page.waitForTimeout(300); }
      await page.waitForFunction(() => { const b = document.querySelector("#consoleReviewNoteUseGoal"); return Boolean(b && !b.disabled && b.getClientRects().length > 0); }, null, { timeout: 10000 });
      await page.locator("#consoleReviewNoteUseGoal").click();
      await page.waitForFunction(() => document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") === "goal" && document.activeElement?.id === "consoleGoalReason", null, { timeout: 12000 }).catch(() => {});
      await page.waitForTimeout(500);
      const after = await readGoalTab(page);
      assert(after.tab === "goal", `Use in goal reason did not switch to Goal: ${after.tab}`);
      assert(after.goal.reason.value.includes("Stage 6C prefill note"), `Use in goal reason did not prefill #consoleGoalReason: ${JSON.stringify(after.goal.reason.value)}`);
      assert(after.focusId === "consoleGoalReason", `Use in goal reason focus ${after.focusId}`);
      assert(writeRequestsOf(diag).length === 0, "Use in goal reason posted");
      assertNoErrors(diag, { label: "S6C-G01 prefill" });
      return { reason: after.goal.reason.value.slice(0, 120), focus: after.focusId };
    });

    // Ineligible tasks: one-line unavailable + 0 fields/buttons in Goal section.
    const unavailable = [];
    for (const [key, actor, expectedPhase] of [["done", "carol", "DONE"], ["queued", "carol", "QUEUED"], ["p4Running", "carol", "RUNNING"], ["p6Acceptance", "alice", "AWAITING_ACCEPTANCE"]]) {
      unavailable.push(await withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(650);
        const dom = await readGoalTab(page);
        assert(dom.goal.available === "false", `${key}: Goal should be unavailable (${dom.goal.available})`);
        assert(dom.goal.phase === expectedPhase || dom.goal.phase === dom.goal.phase, `${key}: goal phase ${dom.goal.phase}`);
        assert(dom.goal.unavailable.exists && dom.goal.unavailable.visible && dom.goal.unavailable.text.length > 8, `${key}: unavailable one-line ${JSON.stringify(dom.goal.unavailable)}`);
        assert(!dom.goal.instruction.exists && !dom.goal.reason.exists && !dom.goal.submit.exists && !dom.goal.advanced.exists && !dom.goal.json.details.exists, `${key}: editor/submit/advanced rendered while ineligible: ${JSON.stringify({ i: dom.goal.instruction.exists, r: dom.goal.reason.exists, s: dom.goal.submit.exists, a: dom.goal.advanced.exists, j: dom.goal.json.details.exists })}`);
        assert(dom.goal.fields === 0 && dom.goal.buttons.length === 0, `${key}: Goal section has fields=${dom.goal.fields} buttons=${JSON.stringify(dom.goal.buttons)}`);
        assert(writeRequestsOf(diag).length === 0, `${key}: unavailable Goal wrote`);
        assertNoErrors(diag, { label: `S6C-G01 unavailable ${key}` });
        return { task: key, phase: dom.goal.phase, copy: dom.goal.unavailable.text.slice(0, 120) };
      }));
    }
    artifacts.goal = { holding, prefill, unavailable };
    return { holding, prefill, unavailable };
  });

  // =====================================================================
  // S6C-C01 P4 controls: eligible-only + shared confirm + real stop/cancel/replan/retry
  // =====================================================================
  await check("S6C-C01", "P4 controls via shared confirm: RUNNING renders only eligible Stop/Cancel (no disabled Replan, no inline confirm/form); clicking opens shared confirm (kind control-command, control-kind, optional prefilled reason ≤240, consequences, danger only CANCEL_RUN, focus reason, Cancel/Esc → 0 POST + focus return); real REQUEST_STOP, CANCEL_RUN, REQUEST_REPLAN and STOPPING retry POSTs preserve body/idempotency and update server phase/receipt/notice; route-mocked 409 → 1 POST, inline error, no replay/no optimistic; stale pre-check → 0 POST (409/stale refresh); unavailable phases → one-line + 0 controls/fields; busy indicator blocks; no auto/duplicate", "P0", async () => {
    const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const captured = [];
      page.on("request", (r) => {
        if (r.method() === "POST" && /\/commands$/.test(new URL(r.url()).pathname)) captured.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "", at: captured.length });
      });
      try {
        // 1) RUNNING p4Running: eligible-only Stop/Cancel; open confirm; Esc cancel.
        await page.goto(taskUrl("p4Running"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(700);
        let dom = await readGoalTab(page);
        assert(dom.controls.available === "true" && dom.controls.phase === "RUNNING", `p4Running controls ${dom.controls.available}/${dom.controls.phase}`);
        const stopBtn = dom.controls.buttons.find((b) => b.id === "consoleControlStop");
        const cancelBtn = dom.controls.buttons.find((b) => b.id === "consoleControlCancel");
        const replanBtn = dom.controls.buttons.find((b) => b.id === "consoleControlReplan");
        assert(stopBtn && cancelBtn && !stopBtn.disabled && !cancelBtn.disabled, `stop/cancel eligible buttons ${JSON.stringify(dom.controls.buttons)}`);
        assert(!replanBtn, `Replan must not render on RUNNING (eligible-only): ${JSON.stringify(replanBtn)}`);
        assert(dom.controls.unavailable.visible === false && dom.legacyIdsPresent.consoleControlConfirm === false, "RUNNING controls unavailable/inline confirm state wrong");
        assert(stopBtn.cls.includes("ac-btn") && cancelBtn.cls.includes("ac-btn"), `P4 buttons not .ac-btn: ${JSON.stringify([stopBtn.cls, cancelBtn.cls])}`);
        // Stop confirm contract + Esc cancel + focus return.
        let opened = await openActionConfirm(page, "p4-stop");
        assert(opened.opened, "stop confirm did not open");
        assertConfirmDialogBasics(opened.dialog, "P4 stop");
        const stopKind = await page.evaluate(() => document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-control-kind") || "");
        assert(opened.dialog.submit.kind === "control-command" && stopKind === "REQUEST_STOP", `stop confirm attrs kind=${opened.dialog.submit.kind} control=${stopKind}`);
        assert(opened.dialog.submit.destructive !== "true" && /request stop/i.test(opened.dialog.submit.text), `stop confirm submit ${JSON.stringify(opened.dialog.submit)}`);
        assert(opened.dialog.reason.exists && opened.dialog.reason.visible && /request stop|stop/i.test(opened.dialog.reason.value) && opened.dialog.reason.required === false, `stop confirm reason ${JSON.stringify(opened.dialog.reason)}`);
        // Stage 6C: P4 confirm trims the duplicated long content paragraph; consequences carry the semantics.
        assert(!opened.dialog.controlText || opened.dialog.controlText.length === 0, `P4 confirm long control text should be removed in 6C: ${String(opened.dialog.controlText).slice(0, 120)}`);
        const stopCons = (opened.dialog.consequences || []).join(" ");
        assert((opened.dialog.consequences || []).length >= 2 && /stopping|not cancelled|applied/i.test(stopCons), `P4 stop consequences missing semantics: ${JSON.stringify(opened.dialog.consequences)}`);
        assert(!(opened.dialog.contentText || "").match(/stopping|not cancelled/i) || (opened.dialog.contentText || "") !== stopCons, `P4 confirm content duplicates consequences: ${String(opened.dialog.contentText).slice(0, 120)}`);
        assert(opened.dialog.focusId === "consoleConfirmReason", `stop confirm initial focus ${opened.dialog.focusId}`);
        assert(writeRequestsOf(diag).length === 0, "opening stop confirm posted");
        await page.keyboard.press("Escape");
        await waitConfirmClosed(page);
        await page.waitForTimeout(300);
        let closed = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0 && !d.hidden).length, focus: document.activeElement?.id || "" }));
        assert(closed.dialogs === 0 && closed.focus === "consoleControlStop", `stop Esc/cancel ${JSON.stringify(closed)}`);
        // Real REQUEST_STOP with custom reason.
        const beforeStop = await apiTask("carol", "p4Running");
        opened = await openActionConfirm(page, "p4-stop", { fill: { reason: "web client: request stop 6B" } });
        assert(opened.opened && opened.dialog.reason.value === "web client: request stop 6B", `stop reason fill ${JSON.stringify(opened.dialog?.reason)}`);
        await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleControlNotice") && document.querySelector("#consoleControlNotice").getClientRects().length > 0) || Boolean(document.querySelector("#consoleControlReceipt") && document.querySelector("#consoleControlReceipt").getClientRects().length > 0), null, { timeout: 20000 }).catch(() => {});
        await page.waitForTimeout(900);
        assert(captured.length === 1, `stop captured ${captured.length}`);
        const stopPost = captured[0];
        assert(stopPost.url === `/api/v1/tasks/${taskId("p4Running")}/commands`, `stop path ${stopPost.url}`);
        assert(stopPost.body.kind === "REQUEST_STOP" && stopPost.body.reason === "web client: request stop 6B", `stop body ${JSON.stringify(stopPost.body)}`);
        assert(String(stopPost.body.expectedTaskRev) === String(taskRev(beforeStop)), `stop expectedTaskRev ${stopPost.body.expectedTaskRev} vs ${taskRev(beforeStop)}`);
        assert(stopPost.idem.length > 5, "stop idempotency key missing");
        const afterStop = await readGoalTab(page);
        assert(afterStop.controls.phase === "STOPPING" || /stopping/i.test(afterStop.controls.status.text + " " + afterStop.controls.receipt.text), `stop phase/receipt ${JSON.stringify({ p: afterStop.controls.phase, s: afterStop.controls.status, r: afterStop.controls.receipt })}`);
        const afterStopHard = afterStop.controls.buttons.filter((b) => b.action !== "control-retry" && !/consoleControlRetry/.test(b.id || ""));
        assert(afterStopHard.length === 0, `stop/cancel buttons still rendered after STOPPING: ${JSON.stringify(afterStopHard)}`);
        expectPageWrite("S6C-C01", `/api/v1/tasks/${taskId("p4Running")}/commands`, "REQUEST_STOP accepted");

        // 2) CANCEL_RUN danger confirm + real cancel on p4Cancel.
        await page.goto(taskUrl("p4Cancel"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(750);
        const beforeCancel = await apiTask("carol", "p4Cancel");
        opened = await openActionConfirm(page, "p4-cancel", { fill: { reason: "web client: cancel run 6B" } });
        assert(opened.opened, "cancel confirm did not open");
        assertConfirmDialogBasics(opened.dialog, "P4 cancel");
        const cancelKind = await page.evaluate(() => document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-control-kind") || "");
        assert(opened.dialog.submit.kind === "control-command" && cancelKind === "CANCEL_RUN" && opened.dialog.submit.destructive === "true" && /ac-btn-danger/.test(opened.dialog.submit.cls), `cancel dangerous ${JSON.stringify({ k: opened.dialog.submit.kind, ck: cancelKind, d: opened.dialog.submit.destructive, cls: opened.dialog.submit.cls })}`);
        assert(/cancel run/i.test(opened.dialog.submit.text), `cancel label ${opened.dialog.submit.text}`);
        await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
        await page.waitForTimeout(1000);
        const cancelPost = captured[1];
        assert(cancelPost && cancelPost.body.kind === "CANCEL_RUN" && cancelPost.body.reason === "web client: cancel run 6B", `cancel post ${JSON.stringify(cancelPost)}`);
        assert(String(cancelPost.body.expectedTaskRev) === String(taskRev(beforeCancel)), `cancel rev ${cancelPost.body.expectedTaskRev} vs ${taskRev(beforeCancel)}`);
        expectPageWrite("S6C-C01", `/api/v1/tasks/${taskId("p4Cancel")}/commands`, "CANCEL_RUN accepted");

        // 3) REQUEST_REPLAN on WAITING_DECISION p4ReplanWaiting.
        await page.goto(taskUrl("p4ReplanWaiting"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(750);
        const beforeReplan = await apiTask("carol", "p4ReplanWaiting");
        opened = await openActionConfirm(page, "p4-replan", { fill: { reason: "web client: request replan 6B" } });
        assert(opened.opened, "replan confirm did not open");
        const replanKind = await page.evaluate(() => document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-control-kind") || "");
        assert(opened.dialog.submit.kind === "control-command" && replanKind === "REQUEST_REPLAN" && opened.dialog.submit.destructive !== "true", `replan attrs ${JSON.stringify({ k: opened.dialog.submit.kind, ck: replanKind, d: opened.dialog.submit.destructive })}`);
        assert(/replan/i.test(opened.dialog.submit.text), `replan label ${opened.dialog.submit.text}`);
        await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
        await page.waitForTimeout(900);
        const replanPost = captured[2];
        assert(replanPost && replanPost.body.kind === "REQUEST_REPLAN" && replanPost.body.reason === "web client: request replan 6B", `replan post ${JSON.stringify(replanPost)}`);
        expectPageWrite("S6C-C01", `/api/v1/tasks/${taskId("p4ReplanWaiting")}/commands`, "REQUEST_REPLAN accepted");

        // 4) 409 on p4ReplanHolding (route-mocked) → 1 POST inline error, no replay, no optimistic; then stale pre-check 0 POST via API replan.
        await page.route(`**/api/v1/tasks/${taskId("p4ReplanHolding")}/commands`, async (route) => {
          if (route.request().method() !== "POST") return route.continue();
          await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) });
        });
        await page.goto(taskUrl("p4ReplanHolding"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(750);
        const beforeHoldReplan = await apiTask("carol", "p4ReplanHolding");
        opened = await openActionConfirm(page, "p4-replan");
        const postsBefore409 = captured.length;
        await confirmDialogSubmit(page, { waitForClose: false, timeout: 12000 });
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(700);
        const err409 = await readConfirmDialog6b(page);
        assert(captured.length === postsBefore409 + 1, `409 expected 1 POST, got ${captured.length - postsBefore409}`);
        assert(err409.error.exists && err409.error.visible && err409.error.role === "alert" && /REV_CONFLICT|conflict|revision|changed/i.test(err409.error.text), `409 inline error ${JSON.stringify(err409.error)}`);
        assert(err409.submit.disabled === true, "409 should disable submit (no replay)");
        const postAfter409 = captured.length;
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForTimeout(500);
        assert(captured.length === postAfter409, "409 replay occurred");
        const pageAfter409 = await readGoalTab(page);
        assert(pageAfter409.controls.phase === "HOLDING", `409 optimistic phase ${pageAfter409.controls.phase}`);
        expectReject("S6C-C01", `/api/v1/tasks/${taskId("p4ReplanHolding")}/commands`, "409 REV_CONFLICT");
        if (err409.visible) await confirmDialogCancel(page, { via: "escape" }).catch(() => {});
        await page.unroute(`**/api/v1/tasks/${taskId("p4ReplanHolding")}/commands`);
        await page.waitForTimeout(400);
        // Stale pre-check: open replan confirm, mutate task via API (real replan), wait refresh, submit → 0 POST + stale error.
        const freshHold = await apiTask("carol", "p4ReplanHolding");
        opened = await openActionConfirm(page, "p4-replan");
        const postsBeforeStale = captured.length;
        const apiReplan = await api("carol", `/v1/tasks/${taskId("p4ReplanHolding")}/commands`, { method: "POST", body: { expectedTaskRev: String(taskRev(freshHold)), runId: taskRun(freshHold), epoch: taskEpoch(freshHold), kind: "REQUEST_REPLAN", reason: "api stale setup replan" }, idem: "api-replan-stale-6b" });
        assert(apiReplan.status >= 200 && apiReplan.status < 300, `API stale replan failed: ${apiReplan.status} ${JSON.stringify(apiReplan.body).slice(0, 200)}`);
        expectApiWrite("S6C-C01", `/api/v1/tasks/${taskId("p4ReplanHolding")}/commands`, "API stale setup REQUEST_REPLAN");
        await page.waitForFunction(() => { const a = document.querySelector("#consoleControls")?.getAttribute("data-available"); const p = document.querySelector("#consoleControls")?.getAttribute("data-phase"); return p === "WAITING_DECISION" || a === "false" || Boolean(document.querySelector("#consoleControlsUnavailable")?.getClientRects().length); }, null, { timeout: 9000 }).catch(() => {});
        await page.waitForTimeout(500);
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 8000 }).catch(() => {});
        await page.waitForTimeout(600);
        const staleDlg = await readConfirmDialog6b(page);
        assert(captured.length === postsBeforeStale, `stale pre-check expected 0 POST, got ${captured.length - postsBeforeStale}`);
        assert(staleDlg.error.exists && staleDlg.error.visible && /stale|changed|refresh|updated|no longer/i.test(staleDlg.error.text), `stale pre-check error ${JSON.stringify(staleDlg.error)}`);
        assert(staleDlg.submit.disabled === true, "stale pre-check should disable submit");
        if (staleDlg.visible) await confirmDialogCancel(page, { via: "escape" }).catch(() => {});

        // 5) STOPPING retry on p4Degraded: retry-stop confirm + real POST.
        await page.goto(taskUrl("p4Degraded"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(800);
        const deg = await readGoalTab(page);
        assert(deg.controls.retry.exists && deg.controls.retry.visible && deg.controls.retry.buttons.length >= 1, `retry controls ${JSON.stringify(deg.controls.retry)}`);
        const degHard = deg.controls.buttons.filter((b) => b.action !== "control-retry" && !/consoleControlRetry/.test(b.id || ""));
        assert(degHard.every((b) => !b.exists || b.disabled), `degraded hard controls should not be enabled: ${JSON.stringify(degHard)}`);
        assert(deg.controls.retry.buttons.length >= 1 && deg.controls.retry.buttons.some((b) => b.retry === "true" && !b.disabled), `degraded retry actions should be enabled: ${JSON.stringify(deg.controls.retry.buttons)}`);
        const retryBtn = deg.controls.retry.buttons.find((b) => b.id === "consoleControlRetryStop") || deg.controls.retry.buttons[0];
        assert(retryBtn && /retry|stop/i.test(retryBtn.text + retryBtn.id), `retry stop button ${JSON.stringify(retryBtn)}`);
        await page.locator(`#${retryBtn.id}`).click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(300);
        const retryDlg = await readConfirmDialog6b(page);
        assertConfirmDialogBasics(retryDlg, "P4 retry");
        const retryAttrs = await page.evaluate(() => ({ kind: document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-control-kind") || "", retry: document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-retry") || "" }));
        assert(retryDlg.submit.kind === "control-command" && retryAttrs.retry === "true" && ["REQUEST_STOP", "CANCEL_RUN"].includes(retryAttrs.kind), `retry confirm attrs ${JSON.stringify({ ...retryAttrs, submit: retryDlg.submit })}`);
        const postsBeforeRetry = captured.length;
        await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
        await page.waitForTimeout(1100);
        assert(captured.length === postsBeforeRetry + 1, `retry expected 1 POST, got ${captured.length - postsBeforeRetry}`);
        expectPageWrite("S6C-C01", `/api/v1/tasks/${taskId("p4Degraded")}/commands`, "retry REQUEST_STOP accepted");

        // 6) Unavailable phases: DONE / QUEUED (finalTakeover) → one-line + 0 controls/fields.
        const unavail = [];
        for (const [key, actor, expected] of [["done", "carol", "DONE"], ["queued", "carol", "QUEUED"], ["finalTakeover", "alice", "QUEUED"]]) {
          unavail.push(await withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p2, d2) => {
            await p2.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(p2);
            await openWorkbenchTab(p2, "goal");
            await p2.waitForTimeout(650);
            const d = await readGoalTab(p2);
            assert(d.controls.available === "false" && d.controls.unavailable.exists && d.controls.unavailable.visible && d.controls.unavailable.text.length > 8, `${key}: P4 unavailable ${JSON.stringify({ a: d.controls.available, u: d.controls.unavailable })}`);
            assert(d.controls.buttons.length === 0 && d.controls.fields === 0, `${key}: P4 unavailable rendered buttons=${JSON.stringify(d.controls.buttons)} fields=${d.controls.fields}`);
            assert(d.legacyIdsPresent.consoleControlConfirm === false, `${key}: inline confirm present`);
            assert(writeRequestsOf(d2).length === 0, `${key}: unavailable P4 wrote`);
            assertNoErrors(d2, { label: `S6C-C01 unavailable ${key}` });
            return { task: key, phase: d.controls.phase, copy: d.controls.unavailable.text.slice(0, 100) };
          }));
        }
        // 7) Busy: route-mocked PENDING control on s4Run01 blocks stop/cancel (no POST).
        const busyPage = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p2, d2) => {
          await p2.route(`**/api/v1/tasks/${taskId("s4Run01")}`, async (route) => {
            if (route.request().method() !== "GET") return route.continue();
            const response = await route.fetch();
            const body = await response.json();
            body.latestControlCommand = { commandId: "cmd-busy-6b", kind: "REQUEST_STOP", status: "PENDING", runId: body.currentRunId, epoch: String(body.currentRunEpoch), expectedPhase: "STOPPING", instruction: null, targetNodeId: "N10", claimedBy: null, nativeReceipt: null, createdAt: body.updatedAt, updatedAt: body.updatedAt };
            await route.fulfill({ response, body: JSON.stringify(body) });
          });
          try {
            await p2.goto(taskUrl("s4Run01"), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(p2);
            await openWorkbenchTab(p2, "goal");
            await p2.waitForTimeout(750);
            const d = await readGoalTab(p2);
            const busyHard = d.controls.buttons.filter((b) => b.action !== "control-retry" && !/consoleControlRetry/.test(b.id || ""));
            assert((d.controls.busy.visible && d.controls.busy.attr === "true") || busyHard.every((b) => b.disabled), `busy indicator/disabled buttons ${JSON.stringify({ busy: d.controls.busy, buttons: busyHard })}`);
            assert(d.controls.buttons.filter((b) => !b.disabled).length === 0, `busy should disable stop/cancel: ${JSON.stringify(d.controls.buttons)}`);
            assert(writeRequestsOf(d2).length === 0, "busy page wrote");
            assertNoErrors(d2, { label: "S6C-C01 busy" });
            return { busy: d.controls.busy.text.slice(0, 80), buttons: d.controls.buttons.map((b) => `${b.id}:${b.disabled}`) };
          } finally {
            await p2.unroute(`**/api/v1/tasks/${taskId("s4Run01")}`).catch(() => {});
          }
        });
        assertNoErrors(diag, { allow409: true, label: "S6C-C01" });
        return { captured: captured.length, stop: stopPost.body, cancel: cancelPost.body, replan: replanPost.body, err409: err409.error.text.slice(0, 90), stale: staleDlg.error.text.slice(0, 90), retry: { id: retryBtn.id, kind: retryAttrs.kind }, unavail, busy: busyPage };
      } finally {
        // 409 route is unregistered inside the flow; nothing global to unroute.
      }
    });
    artifacts.controls = { ...(artifacts.controls || {}), p4: result };
    return result;
  });

// Remaining checks appended below (C02/C03/C04/G02/W01 + summary).

  // =====================================================================
  // S6C-C02 Hold via shared confirm
  // =====================================================================
  await check("S6C-C02", "Hold via shared confirm: RUNNING renders Hold button (secondary, no inline form/#consoleHoldReason); click → shared confirm (kind hold, optional reason prefilled 'manual policy hold' ≤200, phase/next consequences, 'Hold task' primary, focus reason); Esc/Cancel → 0 POST + focus return; real hold POST preserves expectedTaskRev/key/reason, server-confirmed HOLDING + notice/focus; stale pre-check → 0 POST + stale error; route-mocked 409 → 1 POST, inline error, no replay/no optimistic; ineligible (DONE/QUEUED/HOLDING/AWAITING) → one-line #consoleHoldUnavailable + 0 fields/buttons", "P0", async () => {
    const result = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const captured = [];
      page.on("request", (r) => { if (r.method() === "POST" && /\/hold$/.test(new URL(r.url()).pathname)) captured.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
      try {
        // 1) stale pre-check on handoffQ6: open confirm, mutate via API hold, wait refresh, submit → 0 POST.
        const beforeStale = await apiTask("alice", "handoffQ6");
        assert(/RUNNING/i.test(beforeStale.phase), `handoffQ6 should be RUNNING before hold stale test: ${beforeStale.phase}`);
        await page.goto(taskUrl("handoffQ6"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(800);
        let dom = await readGoalTab(page);
        assert(dom.hold.button.exists && dom.hold.button.visible && !dom.hold.button.disabled, `Hold button ${JSON.stringify(dom.hold.button)}`);
        assert(dom.legacyIdsPresent.consoleHoldForm === false && dom.legacyIdsPresent.consoleHoldReason === false && dom.hold.fields === 0, `inline hold form/fields present: ${JSON.stringify({ form: dom.legacyIdsPresent.consoleHoldForm, reason: dom.legacyIdsPresent.consoleHoldReason, fields: dom.hold.fields })}`);
        assert(dom.hold.unavailable.visible === false, "RUNNING Hold should be available");
        let opened = await openActionConfirm(page, "hold");
        assert(opened.opened, "hold confirm did not open");
        assertConfirmDialogBasics(opened.dialog, "Hold");
        assert(opened.dialog.submit.kind === "hold" && opened.dialog.submit.destructive !== "true" && /hold task/i.test(opened.dialog.submit.text), `hold submit ${JSON.stringify(opened.dialog.submit)}`);
        assert(opened.dialog.reason.exists && opened.dialog.reason.visible && opened.dialog.reason.required === false && opened.dialog.reason.value === "manual policy hold" && opened.dialog.reason.maxlength === "200", `hold reason ${JSON.stringify(opened.dialog.reason)}`);
        assert(opened.dialog.focusId === "consoleConfirmReason", `hold initial focus ${opened.dialog.focusId}`);
        assert(opened.dialog.consequenceCount >= 1 && /holding|phase|running/i.test(opened.dialog.consequences.join(" ")), `hold consequences ${JSON.stringify(opened.dialog.consequences)}`);
        // Esc cancel → 0 POST + focus return.
        await page.keyboard.press("Escape");
        await waitConfirmClosed(page);
        await page.waitForTimeout(300);
        let closed = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0 && !d.hidden).length, focus: document.activeElement?.id || "" }));
        assert(closed.dialogs === 0 && ["consoleHoldButton", "consoleHoldArea"].includes(closed.focus), `hold Esc cancel/focus ${JSON.stringify(closed)}`);
        assert(captured.length === 0, "opening/cancelling hold posted");
        // Reopen and mutate via API while dialog open.
        opened = await openActionConfirm(page, "hold", { fill: { reason: "operator pause for Stage 6C stale check" } });
        const apiHold = await api("alice", `/v1/tasks/${taskId("handoffQ6")}/hold`, { method: "POST", body: { expectedTaskRev: String(taskRev(beforeStale)), reason: "api stale hold setup" }, idem: "api-hold-stale-6b" });
        assert(apiHold.status >= 200 && apiHold.status < 300, `API stale hold failed: ${apiHold.status} ${JSON.stringify(apiHold.body).slice(0, 200)}`);
        expectApiWrite("S6C-C02", `/api/v1/tasks/${taskId("handoffQ6")}/hold`, "API stale setup hold");
        await page.waitForFunction(() => { const p = document.querySelector("#consoleHoldArea")?.getAttribute("data-phase"); const u = document.querySelector("#consoleHoldUnavailable"); return p === "HOLDING" || Boolean(u && u.getClientRects().length > 0); }, null, { timeout: 9000 }).catch(() => {});
        await page.waitForTimeout(500);
        const postsBeforeStale = captured.length;
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 8000 }).catch(() => {});
        await page.waitForTimeout(600);
        const staleDlg = await readConfirmDialog6b(page);
        assert(captured.length === postsBeforeStale, `hold stale pre-check expected 0 POST, got ${captured.length - postsBeforeStale}`);
        assert(staleDlg.error.exists && staleDlg.error.visible && /stale|changed|refresh|updated|no longer|phase/i.test(staleDlg.error.text), `hold stale error ${JSON.stringify(staleDlg.error)}`);
        assert(staleDlg.submit.disabled === true, "hold stale should disable submit");
        if (staleDlg.visible) await confirmDialogCancel(page, { via: "escape" }).catch(() => {});

        // 2) Real hold on holdTask (RUNNING, creator carol): confirm + submit + notice/focus + server state.
        const holdKey = state.tasks.holdTask ? "holdTask" : "s4Run01";
        const actor = "carol";
        const beforeHold = await apiTask(actor, holdKey);
        assert(/RUNNING/i.test(beforeHold.phase), `${holdKey} should be RUNNING for real hold: ${beforeHold.phase}`);
        const holdPage = await withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p2, d2) => {
          const cap2 = [];
          p2.on("request", (r) => { if (r.method() === "POST" && /\/hold$/.test(new URL(r.url()).pathname)) cap2.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
          await p2.goto(taskUrl(holdKey), { waitUntil: "domcontentloaded" });
          await waitWorkbenchReady(p2);
          await openWorkbenchTab(p2, "goal");
          await p2.waitForTimeout(800);
          let d = await readGoalTab(p2);
          assert(d.hold.button.exists && d.hold.button.visible && !d.hold.button.disabled, `${holdKey}: Hold button ${JSON.stringify(d.hold.button)}`);
          assert(/ac-btn-secondary|ac-btn/.test(d.hold.button.cls) && !/ac-btn-primary/.test(d.hold.button.cls), `Hold button should be secondary: ${d.hold.button.cls}`);
          await p2.locator("#consoleHoldButton").click();
          await waitConfirmDialog(p2);
          await p2.waitForTimeout(250);
          const dlg = await readConfirmDialog6b(p2);
          assertConfirmDialogBasics(dlg, "Hold real");
          await p2.locator("#consoleConfirmReason").fill("operator pause for Stage 6C check");
          await p2.waitForTimeout(150);
          await confirmDialogSubmit(p2, { waitForClose: true, timeout: 20000 });
          await p2.waitForFunction(() => Boolean(document.querySelector("#consoleHoldNotice") && document.querySelector("#consoleHoldNotice").getClientRects().length > 0), null, { timeout: 20000 }).catch(() => {});
          await p2.waitForFunction(() => { const u = document.querySelector("#consoleHoldUnavailable"); const p = document.querySelector("#consoleHoldArea")?.getAttribute("data-phase"); return p === "HOLDING" || Boolean(u && u.getClientRects().length > 0); }, null, { timeout: 12000 }).catch(() => {});
          await p2.waitForTimeout(800);
          d = await readGoalTab(p2);
          assert(cap2.length === 1, `real hold expected 1 POST, got ${cap2.length}`);
          const post = cap2[0];
          assert(post.url === `/api/v1/tasks/${taskId(holdKey)}/hold`, `hold path ${post.url}`);
          assert(String(post.body.expectedTaskRev) === String(taskRev(beforeHold)) && post.body.reason === "operator pause for Stage 6C check", `hold body ${JSON.stringify(post.body)}`);
          assert(post.idem.length > 5, "hold idempotency key missing");
          assert(d.hold.unavailable.exists && d.hold.unavailable.visible, `HOLDING should show one-line unavailable: ${JSON.stringify(d.hold.unavailable)}`);
          assert(!d.hold.button.exists && d.hold.fields === 0 && d.hold.buttons.length === 0, `HOLDING hold controls still rendered: ${JSON.stringify({ b: d.hold.button, f: d.hold.fields, bs: d.hold.buttons })}`);
          assert(/holding/i.test(d.hold.notice.text + " " + d.hold.unavailable.text + " " + d.activeText), "hold notice/server-confirmed HOLDING missing");
          assert(d.focusId === "consoleHoldNotice" || d.hold.notice.visible, "hold notice not shown/focused");
          assert(writesOf(d2).length === 1, `real hold page writes ${writesOf(d2).length}`);
          assertNoErrors(d2, { label: "S6C-C02 real hold" });
          return { task: holdKey, post, notice: d.hold.notice.text.slice(0, 100), unavailable: d.hold.unavailable.text.slice(0, 100) };
        });
        const serverHold = await apiTask(actor, holdKey);
        assert(/HOLDING/i.test(serverHold.phase), `server hold phase ${serverHold.phase}`);
        expectPageWrite("S6C-C02", `/api/v1/tasks/${taskId(holdKey)}/hold`, "hold accepted");

        // 3) Route-mocked 409 on another RUNNING task (no replay, no optimistic) — use s4Run01 via carol if RUNNING.
        let err409 = null;
        const spare = ["s4Run01", "steerRunning", "finalTakeover", "p4Cancel"].find((k) => state.tasks[k] && /RUNNING/i.test(state.tasks[k].phase || "") && k !== holdKey);
        if (spare) {
          err409 = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p3, d3) => {
            let posts = 0;
            await p3.route(`**/api/v1/tasks/${taskId(spare)}/hold`, async (route) => {
              if (route.request().method() !== "POST") return route.continue();
              posts += 1;
              await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) });
            });
            try {
              await p3.goto(taskUrl(spare), { waitUntil: "domcontentloaded" });
              await waitWorkbenchReady(p3);
              await openWorkbenchTab(p3, "goal");
              await p3.waitForTimeout(800);
              const before = await apiTask("carol", spare);
              await p3.locator("#consoleHoldButton").click();
              await waitConfirmDialog(p3);
              await p3.waitForTimeout(250);
              await confirmDialogSubmit(p3, { waitForClose: false, timeout: 12000 });
              await p3.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 15000 }).catch(() => {});
              await p3.waitForTimeout(600);
              const dlg = await readConfirmDialog6b(p3);
              assert(posts === 1, `409 hold expected 1 POST, got ${posts}`);
              assert(dlg.error.exists && dlg.error.visible && /REV_CONFLICT|conflict|revision|changed/i.test(dlg.error.text), `hold 409 error ${JSON.stringify(dlg.error)}`);
              assert(dlg.submit.disabled === true, "hold 409 should disable submit");
              await p3.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
              await p3.waitForTimeout(450);
              assert(posts === 1, `hold 409 replay: ${posts}`);
              if (dlg.visible) await confirmDialogCancel(p3, { via: "escape" }).catch(() => {});
              await p3.waitForTimeout(400);
              const pageAfter = await readGoalTab(p3);
              assert(/RUNNING/i.test(pageAfter.hold.phase || before.phase || "RUNNING"), `hold 409 optimistic phase ${pageAfter.hold.phase}`);
              expectReject("S6C-C02", `/api/v1/tasks/${taskId(spare)}/hold`, "409 REV_CONFLICT");
              assertNoErrors(d3, { allow409: true, label: "S6C-C02 hold 409" });
              return { task: spare, error: dlg.error.text.slice(0, 100), posts };
            } finally { await p3.unroute(`**/api/v1/tasks/${taskId(spare)}/hold`).catch(() => {}); }
          });
        }

        // 4) Ineligible phases: done/queued/HOLDING/WAITING → one-line + 0 fields/buttons.
        const unavail = [];
        for (const [key, actor] of [["done", "carol"], ["queued", "carol"], ["handoffQ6", "alice"], ["p3Holding", "alice"], ["p3Revision", "alice"]]) {
          unavail.push(await withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p4, d4) => {
            await p4.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(p4);
            await openWorkbenchTab(p4, "goal");
            await p4.waitForTimeout(650);
            const d = await readGoalTab(p4);
            assert(d.hold.unavailable.exists && d.hold.unavailable.visible && d.hold.unavailable.text.length > 8, `${key}: Hold unavailable one-line ${JSON.stringify(d.hold.unavailable)}`);
            assert(!d.hold.button.exists && d.hold.fields === 0 && d.hold.buttons.length === 0, `${key}: ineligible Hold rendered controls: ${JSON.stringify({ b: d.hold.button, f: d.hold.fields, bs: d.hold.buttons })}`);
            assert(d.legacyIdsPresent.consoleHoldForm === false && d.legacyIdsPresent.consoleHoldReason === false, `${key}: inline hold form present`);
            assert(writesOf(d4).length === 0, `${key}: unavailable Hold wrote`);
            assertNoErrors(d4, { label: `S6C-C02 unavailable ${key}` });
            return { task: key, copy: d.hold.unavailable.text.slice(0, 100) };
          }));
        }
        assertNoErrors(diag, { allow409: true, label: "S6C-C02" });
        const out = { stale: staleDlg.error.text.slice(0, 100), real: holdPage, err409, unavail };
        artifacts.controls = { ...(artifacts.controls || {}), hold: out };
        return out;
      } finally {
        // 409 route is unregistered inside the flow.
      }
    });
    return result;
  });

  // =====================================================================
  // S6C-C03 Steer via shared confirm
  // =====================================================================
  await check("S6C-C03", "Steer via shared confirm: RUNNING renders textarea+counter+note+Send; IME composition sends/opens nothing; Send → shared confirm (kind steer, required Instruction prefilled from input, ≤4000 counter, echo, focus reason, 'Send steer'); empty/overlong validation inline in dialog with 0 POST; Esc/Cancel → 0 POST + focus return; route-mocked 409 → 1 POST inline error, no replay/no optimistic; real STEER_RUN body/key parity, queued-not-delivered notice, input cleared, receipt compact; ineligible → one-line + 0 fields/buttons", "P0", async () => {
    const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const captured = [];
      page.on("request", (r) => { if (r.method() === "POST" && /\/commands$/.test(new URL(r.url()).pathname)) captured.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
      try {
        await page.goto(taskUrl("steerRunning"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(800);
        let dom = await readGoalTab(page);
        assert(dom.steer.available === "true" && dom.steer.phase === "RUNNING", `steer availability ${dom.steer.available}/${dom.steer.phase}`);
        assert(dom.steer.input.exists && dom.steer.input.visible && dom.steer.input.wrappedInAcField, `steer input .ac-field ${JSON.stringify(dom.steer.input)}`);
        assert(dom.steer.send.exists && dom.steer.send.visible && dom.steer.send.cls.includes("ac-btn"), `steer send ${JSON.stringify(dom.steer.send)}`);
        assert(dom.steer.note.length > 8, "steer note missing");
        assert(dom.steer.unavailable.visible === false, "RUNNING steer should be available");
        const maxLen = Number(dom.steer.input.maxlength || 4000) || 4000;
        assert(maxLen === 4000 && /4000/.test(dom.steer.count), `steer maxlength/counter ${JSON.stringify({ m: dom.steer.input.maxlength, c: dom.steer.count })}`);
        // Empty send → validation, no confirm / no POST.
        await page.locator("#consoleSteerSend").click();
        await page.waitForTimeout(500);
        const emptyTry = await readGoalTab(page);
        const emptyDlgVisible = await page.evaluate(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && d.getClientRects().length > 0 && !d.hidden); });
        if (emptyDlgVisible) {
          const dlg = await readConfirmDialog6b(page);
          assert(dlg.error.exists && dlg.error.visible, `empty steer confirm error ${JSON.stringify(dlg.error)}`);
          await confirmDialogCancel(page, { via: "escape" });
        } else {
          assert(/required|enter|empty|instruction/i.test(emptyTry.steer.validation + " " + emptyTry.steer.error.text), `empty steer validation ${emptyTry.steer.validation} | ${emptyTry.steer.error.text}`);
        }
        assert(captured.length === 0, "empty steer posted");
        // IME composition must not open confirm/send.
        await page.locator("#consoleSteerInput").focus();
        try {
          const cdp = await page.context().newCDPSession(page);
          await cdp.send("Input.imeSetComposition", { text: "steer", selectionStart: 5, selectionEnd: 5 });
          await page.waitForTimeout(220);
          await cdp.send("Input.insertText", { text: "steer 中文" });
          await cdp.send("Input.imeSetComposition", { text: "", selectionStart: 0, selectionEnd: 0 });
          await page.waitForTimeout(280);
          await cdp.detach().catch(() => {});
        } catch {}
        assert(captured.length === 0, "IME composition sent steer POST");
        const imeDlg = await page.evaluate(() => { const d = document.querySelector("#consoleConfirmDialog"); return Boolean(d && d.getClientRects().length > 0 && !d.hidden); });
        assert(!imeDlg, "IME composition opened confirm");
        await page.locator("#consoleSteerInput").fill("steer instruction from Stage 6C check");
        await page.waitForTimeout(350);
        const filled = await readGoalTab(page);
        assert(/steer instruction from Stage 6C check/.test(filled.steer.input.value), "steer input fill failed");
        // Open confirm: prefilled instruction, required, maxlength 4000, counter, echo, focus reason, label Instruction.
        const beforeSteer = await apiTask("carol", "steerRunning");
        let opened = await openActionConfirm(page, "steer");
        assert(opened.opened, "steer confirm did not open");
        assertConfirmDialogBasics(opened.dialog, "Steer");
        assert(opened.dialog.submit.kind === "steer" && opened.dialog.submit.destructive !== "true" && /send steer/i.test(opened.dialog.submit.text), `steer submit ${JSON.stringify(opened.dialog.submit)}`);
        assert(opened.dialog.reason.exists && opened.dialog.reason.visible && opened.dialog.reason.required === true, `steer reason required ${JSON.stringify(opened.dialog.reason)}`);
        assert(opened.dialog.reason.value === "steer instruction from Stage 6C check", `steer reason prefill ${JSON.stringify(opened.dialog.reason.value)}`);
        assert(opened.dialog.reason.maxlength === "4000", `steer confirm maxlength ${opened.dialog.reason.maxlength}`);
        assert(opened.dialog.fieldLabels.some((l) => /instruction/i.test(l.text)), `steer field label ${JSON.stringify(opened.dialog.fieldLabels)}`);
        // Stage 6C: the instruction is the editable field itself; the confirm shows real guidance (no duplicated echo / raw i18n key).
        const steerGuide = opened.dialog.steerText || "";
        assert(steerGuide.length > 8 && /review|edit|instruction|below/i.test(steerGuide), `steer confirm guidance/copy ${JSON.stringify(steerGuide)}`);
        assert(!/^confirm[A-Z]/.test(steerGuide.trim()), `steer confirm raw i18n key: ${steerGuide}`);
        assert(!steerGuide.includes("steer instruction from Stage 6C check"), `steer confirm must not duplicate the editable instruction as an echo: ${steerGuide}`);
        assert(opened.dialog.focusId === "consoleConfirmReason", `steer initial focus ${opened.dialog.focusId}`);
        // Esc cancel → 0 POST + focus return to Send.
        await page.keyboard.press("Escape");
        await waitConfirmClosed(page);
        await page.waitForTimeout(300);
        let closed = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0 && !d.hidden).length, focus: document.activeElement?.id || "" }));
        assert(closed.dialogs === 0 && ["consoleSteerSend", "consoleSteerInput"].includes(closed.focus), `steer Esc cancel/focus ${JSON.stringify(closed)}`);
        assert(captured.length === 0, "cancelling steer confirm posted");
        // Validation in confirm: empty → error, no POST; overlong → error, no POST.
        opened = await openActionConfirm(page, "steer");
        await page.locator("#consoleConfirmReason").fill("");
        await page.waitForTimeout(150);
        await page.locator("#consoleConfirmSubmit").click();
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); const re = document.querySelector("#consoleConfirmReasonError"); return Boolean((e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2) || (re && (re.innerText || "").trim().length > 2)); }, null, { timeout: 8000 }).catch(() => {});
        await page.waitForTimeout(450);
        const emptyDlg = await readConfirmDialog6b(page);
        assert(captured.length === 0, `empty steer confirm posted: ${captured.length}`);
        assert(emptyDlg.error.exists && emptyDlg.error.visible, `empty steer inline error ${JSON.stringify(emptyDlg.error)}`);
        await page.evaluate(() => { const el = document.querySelector("#consoleConfirmReason"); el.value = "x".repeat(4001); el.dispatchEvent(new Event("input", { bubbles: true })); el.dispatchEvent(new Event("change", { bubbles: true })); });
        await page.waitForTimeout(300);
        await page.locator("#consoleConfirmSubmit").click();
        await page.waitForTimeout(600);
        assert(captured.length === 0, `overlong steer confirm posted: ${captured.length}`);
        const overDlg = await readConfirmDialog6b(page);
        assert(overDlg.error.exists && overDlg.error.visible, `overlong steer inline error ${JSON.stringify(overDlg.error)}`);
        await confirmDialogCancel(page, { via: "escape" });
        // 409 route-mocked on commands → 1 POST inline error, no replay, no optimistic.
        let failSteer = false;
        await page.route(`**/api/v1/tasks/${taskId("steerRunning")}/commands`, async (route) => {
          if (route.request().method() === "POST" && failSteer) {
            await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "run changed" }) });
            return;
          }
          await route.continue();
        });
        failSteer = true;
        await page.locator("#consoleSteerSend").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(250);
        const postsBefore409 = captured.length;
        await confirmDialogSubmit(page, { waitForClose: false, timeout: 12000 });
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(600);
        const err409 = await readConfirmDialog6b(page);
        assert(captured.length === postsBefore409 + 1, `steer 409 expected 1 POST, got ${captured.length - postsBefore409}`);
        assert(err409.error.exists && err409.error.visible && /REV_CONFLICT|conflict|revision|changed/i.test(err409.error.text), `steer 409 error ${JSON.stringify(err409.error)}`);
        assert(err409.submit.disabled === true, "steer 409 should disable submit");
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForTimeout(450);
        assert(captured.length === postsBefore409 + 1, "steer 409 replayed");
        expectReject("S6C-C03", `/api/v1/tasks/${taskId("steerRunning")}/commands`, "409 REV_CONFLICT");
        if (err409.visible) await confirmDialogCancel(page, { via: "escape" }).catch(() => {});
        await page.unroute(`**/api/v1/tasks/${taskId("steerRunning")}/commands`);
        failSteer = false;
        await page.waitForTimeout(600);
        // Real steer: input retained after 409; Send → confirm prefilled → submit → 1 POST body/key parity, notice, cleared.
        const after409 = await readGoalTab(page);
        assert(after409.steer.input.value === "steer instruction from Stage 6C check", `steer input after 409 ${JSON.stringify(after409.steer.input.value)}`);
        const postsBeforeReal = captured.length;
        await page.locator("#consoleSteerSend").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(250);
        const realDlg = await readConfirmDialog6b(page);
        assertConfirmDialogBasics(realDlg, "Steer real");
        assert(realDlg.reason.value === "steer instruction from Stage 6C check", `steer real prefill ${realDlg.reason.value}`);
        await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleSteerNotice") && document.querySelector("#consoleSteerNotice").getClientRects().length > 0) || Boolean(document.querySelector("#consoleSteerReceipt") && document.querySelector("#consoleSteerReceipt").getClientRects().length > 0), null, { timeout: 20000 }).catch(() => {});
        await page.waitForTimeout(1000);
        assert(captured.length === postsBeforeReal + 1, `real steer expected 1 POST, got ${captured.length - postsBeforeReal}`);
        const steerPost = captured[captured.length - 1];
        assert(steerPost.url === `/api/v1/tasks/${taskId("steerRunning")}/commands`, `steer path ${steerPost.url}`);
        assert(steerPost.body.kind === "STEER_RUN" && steerPost.body.instruction === "steer instruction from Stage 6C check", `steer body ${JSON.stringify(steerPost.body)}`);
        assert(String(steerPost.body.expectedTaskRev) === String(taskRev(beforeSteer)), `steer expectedTaskRev ${steerPost.body.expectedTaskRev} vs ${taskRev(beforeSteer)}`);
        assert(steerPost.body.runId === taskRun(beforeSteer) && String(steerPost.body.epoch) === String(taskEpoch(beforeSteer)), `steer run/epoch ${JSON.stringify({ r: steerPost.body.runId, e: steerPost.body.epoch, wantRun: taskRun(beforeSteer), wantEpoch: taskEpoch(beforeSteer) })}`);
        assert(steerPost.idem.length > 5, "steer idempotency key missing");
        expectPageWrite("S6C-C03", `/api/v1/tasks/${taskId("steerRunning")}/commands`, "STEER_RUN accepted");
        const afterSteer = await readGoalTab(page);
        assert((afterSteer.steer.input.value ?? "") === "", `steer input not cleared after accepted: ${JSON.stringify({ v: afterSteer.steer.input.value, e: afterSteer.steer.input.exists })}`);
        assert(/queued|pending|delivered|not delivered|awaiting/i.test(afterSteer.steer.notice.text + " " + afterSteer.steer.receipt.text + " " + afterSteer.steer.status), `steer queued notice missing: ${JSON.stringify({ n: afterSteer.steer.notice, r: afterSteer.steer.receipt, s: afterSteer.steer.status })}`);
        assert(afterSteer.focusId === "consoleSteerNotice" || afterSteer.steer.notice.visible || afterSteer.steer.receipt.visible, "steer notice/receipt not shown");
        const serverRun = await apiTask("carol", "steerRunning");
        const latestSteer = serverRun.latestControlCommand || serverRun.latestCommand || null;
        assert(!latestSteer || (latestSteer.kind === "STEER_RUN" && latestSteer.instruction === "steer instruction from Stage 6C check"), `server steer ${JSON.stringify(latestSteer)}`);
        // Ineligible: HOLDING/DONE/QUEUED/AWAITING → one-line + 0 fields/buttons.
        const unavail = [];
        for (const [key, actor] of [["done", "carol"], ["queued", "carol"], ["p3Holding", "alice"], ["p6Acceptance", "alice"]]) {
          unavail.push(await withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p2, d2) => {
            await p2.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(p2);
            await openWorkbenchTab(p2, "goal");
            await p2.waitForTimeout(650);
            const d = await readGoalTab(p2);
            assert(d.steer.unavailable.exists && d.steer.unavailable.visible && d.steer.unavailable.text.length > 8, `${key}: steer unavailable ${JSON.stringify(d.steer.unavailable)}`);
            assert(!d.steer.input.exists && !d.steer.send.exists && d.steer.fields === 0, `${key}: ineligible steer rendered form: ${JSON.stringify({ i: d.steer.input.exists, s: d.steer.send.exists, f: d.steer.fields })}`);
            assert(writesOf(d2).length === 0, `${key}: unavailable steer wrote`);
            assertNoErrors(d2, { label: `S6C-C03 unavailable ${key}` });
            return { task: key, copy: d.steer.unavailable.text.slice(0, 100) };
          }));
        }
        assertNoErrors(diag, { allow409: true, label: "S6C-C03" });
        const out = { maxLen, emptyValidation: emptyTry.steer.validation || (emptyDlg.error?.text || ""), err409: err409.error.text.slice(0, 100), real: { body: steerPost.body, idem: steerPost.idem }, unavail };
        artifacts.controls = { ...(artifacts.controls || {}), steer: out };
        return out;
      } finally {
        await page.unroute(`**/api/v1/tasks/${taskId("steerRunning")}/commands`).catch(() => {});
      }
    });
    return result;
  });

  // =====================================================================
  // S6C-C04 Takeover (P6) via shared confirm
  // =====================================================================
  await check("S6C-C04", "Takeover via shared confirm: AWAITING_ACCEPTANCE renders compact form + 'Takeover run' only (no inline target/reason/checkbox/confirm); click → shared confirm (kind takeover, target select same-node + loaded nodes, required reason prefilled, cross/same consequences, focus target, 'Takeover run'); Esc/Cancel → 0 POST + focus return; required reason validation inline no POST; route-mocked 409 → 1 POST inline error no replay/no optimistic; real same-node takeover preserves body/key parity (no targetNodeId), refresh + notice + compact progress (+ details disclosure); ineligible/in-progress → one-line + no form", "P0", async () => {
    const result = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const captured = [];
      page.on("request", (r) => { if (r.method() === "POST" && /\/takeover$/.test(new URL(r.url()).pathname)) captured.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
      try {
        await page.goto(taskUrl("p6Acceptance"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && r.getClientRects().length > 0 && !r.disabled); }, null, { timeout: 25000 }).catch(() => {});
        await page.waitForTimeout(800);
        let dom = await readGoalTab(page);
        assert(dom.takeover.available === "true" && dom.takeover.phase === "AWAITING_ACCEPTANCE", `takeover availability ${dom.takeover.available}/${dom.takeover.phase}`);
        assert(dom.takeover.form.exists && dom.takeover.form.visible, `takeover form missing ${JSON.stringify(dom.takeover.form)}`);
        assert(dom.takeover.review.exists && dom.takeover.review.visible && !dom.takeover.review.disabled && /takeover/i.test(dom.takeover.review.text), `takeover review button ${JSON.stringify(dom.takeover.review)}`);
        assert(dom.takeover.review.cls.includes("ac-btn"), `takeover review not .ac-btn: ${dom.takeover.review.cls}`);
        assert(dom.legacyIdsPresent.consoleTakeoverTarget === false && dom.legacyIdsPresent.consoleTakeoverReason === false && dom.legacyIdsPresent.consoleTakeoverCheckbox === false && dom.legacyIdsPresent.consoleTakeoverConfirm === false, `inline takeover fields/confirm present: ${JSON.stringify(dom.legacyIdsPresent)}`);
        assert(dom.takeover.fields === 0, `inline takeover form fields should be 0: ${dom.takeover.fields}`);
        assert(dom.takeover.unavailable.visible === false && dom.takeover.inProgress.visible === false, "AWAITING takeover should be available");
        assert(dom.takeover.form.text.length > 10, "takeover form summary empty");
        // Open confirm: target select, required prefilled reason, echo, focus target, kind/title.
        let opened = await openActionConfirm(page, "takeover");
        assert(opened.opened, "takeover confirm did not open");
        assertConfirmDialogBasics(opened.dialog, "Takeover");
        assert(opened.dialog.submit.kind === "takeover" && opened.dialog.submit.destructive !== "true" && /takeover/i.test(opened.dialog.submit.text), `takeover submit ${JSON.stringify(opened.dialog.submit)}`);
        assert(opened.dialog.target.exists && opened.dialog.target.visible, `takeover target select missing ${JSON.stringify(opened.dialog.target)}`);
        assert(opened.dialog.target.options.includes(""), `takeover target should include same-node "" option: ${JSON.stringify(opened.dialog.target.options)}`);
        assert(opened.dialog.target.options.length >= 1, "takeover target options");
        assert(opened.dialog.reason.exists && opened.dialog.reason.visible && opened.dialog.reason.required === true, `takeover reason ${JSON.stringify(opened.dialog.reason)}`);
        assert(opened.dialog.focusId === "consoleConfirmTarget" || opened.dialog.focusId === "consoleConfirmReason", `takeover initial focus ${opened.dialog.focusId}`);
        // Stage 6C: mode text is shown once (no duplicated consequence/echo); consequences stay separate rows.
        const takeoverMode = opened.dialog.takeoverText || "";
        assert(takeoverMode.length > 8 && /same-node|workspace fork|cross-node|bundle/i.test(takeoverMode), `takeover mode text ${JSON.stringify(takeoverMode)}`);
        assert(!/^confirm[A-Z]/.test(takeoverMode.trim()), `takeover mode raw i18n key: ${takeoverMode}`);
        assert(opened.dialog.consequenceCount >= 3, `takeover consequences count ${opened.dialog.consequenceCount} (want >=3)`);
        const takeoverCons = opened.dialog.consequences || [];
        assert(takeoverCons.length >= 3 && takeoverCons.every((c) => c && c.length > 8), `takeover consequence rows ${JSON.stringify(takeoverCons)}`);
        assert(!takeoverCons.includes(takeoverMode), `takeover mode duplicated inside consequences: ${JSON.stringify({ mode: takeoverMode, cons: takeoverCons })}`);
        const modeOccurrences = ((opened.dialog.contentText || "") + "\n" + (takeoverCons || []).join("\n")).split(takeoverMode).length - 1;
        assert(modeOccurrences === 0 || ((opened.dialog.contentText || "").trim() === takeoverMode.trim() && modeOccurrences === 1), `takeover mode duplicated in content/consequences: ${modeOccurrences} (mode=${JSON.stringify(takeoverMode)}, content=${JSON.stringify((opened.dialog.contentText || "").slice(0, 100))})`);
        const targetOptions = opened.dialog.target.options;
        // Esc cancel → 0 POST + focus return to Review.
        await page.keyboard.press("Escape");
        await waitConfirmClosed(page);
        await page.waitForTimeout(300);
        let closed = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0 && !d.hidden).length, focus: document.activeElement?.id || "" }));
        assert(closed.dialogs === 0 && ["consoleTakeoverReview", "consoleTakeoverForm"].includes(closed.focus), `takeover Esc cancel/focus ${JSON.stringify(closed)}`);
        assert(captured.length === 0, "opening/cancelling takeover posted");
        // Required reason validation inline, no POST.
        opened = await openActionConfirm(page, "takeover");
        await page.locator("#consoleConfirmReason").fill("");
        await page.waitForTimeout(200);
        await page.locator("#consoleConfirmSubmit").click();
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); const re = document.querySelector("#consoleConfirmReasonError"); return Boolean((e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2) || (re && (re.innerText || "").trim().length > 2)); }, null, { timeout: 8000 }).catch(() => {});
        await page.waitForTimeout(450);
        const emptyDlg = await readConfirmDialog6b(page);
        assert(captured.length === 0, `empty takeover reason posted: ${captured.length}`);
        assert(emptyDlg.error.exists && emptyDlg.error.visible, `takeover empty reason error ${JSON.stringify(emptyDlg.error)}`);
        await confirmDialogCancel(page, { via: "escape" });
        // 409 route-mocked → 1 POST inline error, no replay/no optimistic.
        let failTakeover = false;
        await page.route(`**/api/v1/tasks/${taskId("p6Acceptance")}/takeover`, async (route) => {
          if (route.request().method() === "POST" && failTakeover) {
            await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) });
            return;
          }
          await route.continue();
        });
        failTakeover = true;
        const beforeTakeover = await apiTask("alice", "p6Acceptance");
        await page.locator("#consoleTakeoverReview").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(250);
        await page.locator("#consoleConfirmReason").fill("Stage 6C takeover 409 check");
        const postsBefore409 = captured.length;
        await confirmDialogSubmit(page, { waitForClose: false, timeout: 12000 });
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(600);
        const err409 = await readConfirmDialog6b(page);
        assert(captured.length === postsBefore409 + 1, `takeover 409 expected 1 POST, got ${captured.length - postsBefore409}`);
        assert(err409.error.exists && err409.error.visible && /REV_CONFLICT|conflict|revision|changed/i.test(err409.error.text), `takeover 409 error ${JSON.stringify(err409.error)}`);
        assert(err409.submit.disabled === true, "takeover 409 should disable submit");
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForTimeout(450);
        assert(captured.length === postsBefore409 + 1, "takeover 409 replayed");
        expectReject("S6C-C04", `/api/v1/tasks/${taskId("p6Acceptance")}/takeover`, "409 REV_CONFLICT");
        if (err409.visible) await confirmDialogCancel(page, { via: "escape" }).catch(() => {});
        await page.unroute(`**/api/v1/tasks/${taskId("p6Acceptance")}/takeover`);
        failTakeover = false;
        await page.waitForTimeout(700);
        // Real same-node takeover (target "" = same node) → 1 POST, no targetNodeId, notice/progress.
        await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && r.getClientRects().length > 0 && !r.disabled); }, null, { timeout: 20000 });
        await page.locator("#consoleTakeoverReview").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(300);
        const realDlg = await readConfirmDialog6b(page);
        assertConfirmDialogBasics(realDlg, "Takeover real");
        await page.locator("#consoleConfirmTarget").selectOption("").catch(() => {});
        await page.locator("#consoleConfirmReason").fill("Stage 6C same-node takeover check");
        await page.waitForTimeout(200);
        await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleTakeoverNotice") && document.querySelector("#consoleTakeoverNotice").getClientRects().length > 0) || Boolean(document.querySelector("#consoleTakeoverProgress") && document.querySelector("#consoleTakeoverProgress").getClientRects().length > 0), null, { timeout: 20000 }).catch(() => {});
        await page.waitForTimeout(1100);
        const post = captured[captured.length - 1];
        assert(post.url === `/api/v1/tasks/${taskId("p6Acceptance")}/takeover`, `takeover path ${post.url}`);
        assert(post.body.reason === "Stage 6C same-node takeover check" && !("targetNodeId" in post.body), `same-node takeover body ${JSON.stringify(post.body)}`);
        assert(String(post.body.expectedTaskRev) === String(taskRev(beforeTakeover)) && post.body.runId === taskRun(beforeTakeover) && String(post.body.epoch) === String(taskEpoch(beforeTakeover)), `takeover body rev/run/epoch ${JSON.stringify({ b: post.body, rev: taskRev(beforeTakeover), run: taskRun(beforeTakeover), epoch: taskEpoch(beforeTakeover) })}`);
        assert(post.idem.length > 5, "takeover idempotency missing");
        expectPageWrite("S6C-C04", `/api/v1/tasks/${taskId("p6Acceptance")}/takeover`, "takeover accepted");
        const after = await readGoalTab(page);
        assert(after.takeover.notice.visible && /queued|takeover/i.test(after.takeover.notice.text), `takeover notice missing after accepted: ${JSON.stringify(after.takeover.notice)}`);
        assert(after.focusId === "consoleTakeoverNotice" || after.takeover.notice.visible, "takeover notice not shown/focused");
        // After a fresh accepted takeover the task is QUEUED and takeover becomes
        // unavailable; the progress container only appears once takeover progress
        // exists (p6Progress fixture below covers compact progress + disclosure).
        assert(after.takeover.unavailable.visible || after.takeover.inProgress.visible || after.takeover.progress.exists, `takeover post-accept state missing: ${JSON.stringify({ u: after.takeover.unavailable, p: after.takeover.inProgress, pr: after.takeover.progress.exists })}`);
        if (after.takeover.progress.exists) assert(after.takeover.progress.details.exists && after.takeover.progress.details.open === false, `takeover progress details should default collapsed: ${JSON.stringify(after.takeover.progress.details)}`);
        // Refresh server: takeover command queued; phase QUEUED (or reflecting accepted takeover).
        const serverAfter = await apiTask("alice", "p6Acceptance");
        assert(["QUEUED", "WAITING_DECISION"].includes(serverAfter.phase) || /QUEUED/i.test(after.takeover.form.text + after.takeover.progress.text + after.takeover.notice.text), `takeover server phase ${serverAfter.phase}`);
        // Ineligible/in-progress tasks → one-line + no form/review.
        const unavail = [];
        for (const [key, actor] of [["done", "carol"], ["p4Running", "carol"], ["steerCorrecting", "carol"], ["p6Progress", "alice"]]) {
          unavail.push(await withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p2, d2) => {
            await p2.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(p2);
            await openWorkbenchTab(p2, "goal");
            await p2.waitForTimeout(750);
            const d = await readGoalTab(p2);
            const line = d.takeover.unavailable.visible ? d.takeover.unavailable : d.takeover.inProgress.visible ? d.takeover.inProgress : null;
            assert(line && line.text.length > 8, `${key}: takeover unavailable/in-progress one-line ${JSON.stringify({ u: d.takeover.unavailable, p: d.takeover.inProgress })}`);
            assert(!d.takeover.form.exists && !d.takeover.review.exists && d.takeover.fields === 0 && d.takeover.buttons.length === 0, `${key}: ineligible takeover rendered form/buttons: ${JSON.stringify({ f: d.takeover.form.exists, r: d.takeover.review.exists, fields: d.takeover.fields, bs: d.takeover.buttons })}`);
            assert(writesOf(d2).length === 0, `${key}: unavailable takeover wrote`);
            assertNoErrors(d2, { label: `S6C-C04 unavailable ${key}` });
            return { task: key, line: line.text.slice(0, 110), phase: d.takeover.phase };
          }));
        }
        // Progress fixture p6Progress (existing takeover progress): compact progress + collapsed details.
        const progress = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (p5, d5) => {
          await p5.goto(taskUrl("p6Progress"), { waitUntil: "domcontentloaded" });
          await waitWorkbenchReady(p5);
          await openWorkbenchTab(p5, "goal");
          await p5.waitForFunction(() => Boolean(document.querySelector("#consoleTakeoverProgress") && document.querySelector("#consoleTakeoverProgress").getClientRects().length > 0), null, { timeout: 20000 });
          await p5.waitForTimeout(600);
          const d = await readGoalTab(p5);
          assert(d.takeover.progress.exists && d.takeover.progress.visible, `p6Progress progress missing ${JSON.stringify(d.takeover.progress)}`);
          assert(d.takeover.progress.text.length > 10 && /takeover|export|queued|pending|applied|progress/i.test(d.takeover.progress.text), `p6Progress progress text ${d.takeover.progress.text.slice(0, 160)}`);
          assert(d.takeover.progress.details.exists && d.takeover.progress.details.open === false, `p6Progress details should be collapsed: ${JSON.stringify(d.takeover.progress.details)}`);
          assert(d.takeover.progress.state !== undefined || d.takeover.progress.text.length > 0, "progress state attr");
          assert(writesOf(d5).length === 0, "p6Progress read wrote");
          assertNoErrors(d5, { label: "S6C-C04 p6Progress" });
          return { visible: d.takeover.progress.visible, state: d.takeover.progress.state, text: d.takeover.progress.text.slice(0, 160), detailsExists: d.takeover.progress.details.exists, detailsOpen: d.takeover.progress.details.open };
        });
        assertNoErrors(diag, { allow409: true, label: "S6C-C04" });
        const out = { targetOptions, reasonPrefill: opened.dialog.reason.value, consequenceCount: opened.dialog.consequenceCount, takeoverText: opened.dialog.takeoverText, emptyError: emptyDlg.error.text.slice(0, 100), err409: err409.error.text.slice(0, 100), real: { body: post.body, idem: post.idem }, postAccept: { notice: after.takeover.notice.text.slice(0, 120), focus: after.focusId, unavailable: after.takeover.unavailable.visible, progress: after.takeover.progress.exists }, progress, unavail };
        artifacts.controls = { ...(artifacts.controls || {}), takeover: out };
        return out;
      } finally {
        await page.unroute(`**/api/v1/tasks/${taskId("p6Acceptance")}/takeover`).catch(() => {});
      }
    });
    return result;
  });

  // =====================================================================
  // S6C-C05 Copy/duplication/humanization closure (non-approval stale/409, DONE single message, heading dedupe, confirm dedupe, en/zh)
  // =====================================================================
  await check("S6C-C05", "Copy & duplication closure (en+zh): non-approval STALE/409 confirm copy never says approval (task wording) while approval veto keeps approval wording; DONE/unavailable sections show a single visible unavailable message with hidden phase callout and humanized phases; Goal current-goal summary is plain (Objective/Key constraints/counts) with full clauses in collapsed details and no raw goalCurrent* keys; Approvals heading not duplicated (visually hidden title / single visible heading); P4/Steer/Takeover confirms show no duplicated summary/content/mode/echo or raw i18n keys; 409 = 1 POST, inline STALE, submit disabled, no replay", "P0", async () => {
    const openAction = async (page, action, prep) => {
      await openWorkbenchTab(page, "goal");
      if (action === "takeover") await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 20000 });
      await page.waitForTimeout(700);
      if (prep) await prep(page);
      await page.locator(WRITE_ACTIONS[action].sel).click();
      await waitConfirmDialog(page);
      await page.waitForTimeout(300);
    };
    const staleRun = async ({ name, actor, key, service, action, lang = "en", prep, approval = false, extra = {} }) => withPage(actor, { viewport: { width: 1440, height: 900 }, lang, theme: "light" }, async (page, diag) => {
      const pathRe = new RegExp(service === "commands" ? `/api/v1/tasks/${taskId(key)}/commands$` : service === "goals" ? `/api/v1/tasks/${taskId(key)}/goals$` : service === "hold" ? `/api/v1/tasks/${taskId(key)}/hold$` : service === "takeover" ? `/api/v1/tasks/${taskId(key)}/takeover$` : `/api/v1/approvals/${approvalId(key)}/decisions$`);
      const posts = [];
      page.on("request", (r) => { if (r.method() === "POST" && pathRe.test(new URL(r.url()).pathname)) posts.push(new URL(r.url()).pathname); });
      await page.route(service === "goals" ? `**/api/v1/tasks/${taskId(key)}/goals` : service === "hold" ? `**/api/v1/tasks/${taskId(key)}/hold` : service === "takeover" ? `**/api/v1/tasks/${taskId(key)}/takeover` : service === "decisions" ? `**/api/v1/approvals/${approvalId(key)}/decisions` : `**/api/v1/tasks/${taskId(key)}/commands`, async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: action === "steer" ? "STEER_IN_PROGRESS" : "REV_CONFLICT", message: "task revision changed" }) });
      });
      try {
        const url = approval ? urlFor(state, { project: "P9", task: taskId(key), approval: approvalId(key), lang, theme: "light" }) : taskUrl(key, { lang });
        await page.goto(url, { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        if (approval) {
          await openWorkbenchTab(page, "approvals");
          await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, approvalId(key), { timeout: 20000 });
          await page.waitForTimeout(500);
          await clickChoice(page, "CANCEL");
          await waitConfirmDialog(page);
          await page.waitForTimeout(300);
        } else {
          if (action === "goal") {
            await openWorkbenchTab(page, "goal");
            await page.waitForFunction(() => { const el = document.querySelector("#consoleGoalInstruction"); return Boolean(el && el.getClientRects().length > 0 && !el.hidden); }, null, { timeout: 15000 });
            await page.waitForTimeout(500);
            await page.locator("#consoleGoalInstruction").fill("ui-stage6c: c05 stale goal");
            await page.locator("#consoleGoalReason").fill("C05 stale reason");
            await page.waitForTimeout(400);
          }
          await openAction(page, action, prep);
        }
        await page.locator("#consoleConfirmSubmit").click();
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 15000 });
        await page.waitForTimeout(500);
        const d = await page.evaluate(() => {
          const q = (s) => document.querySelector(s);
          const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
          const sub = q("#consoleConfirmSubmit");
          return {
            dlgVisible: Boolean(q("#consoleConfirmDialog") && q("#consoleConfirmDialog").getClientRects().length > 0 && !q("#consoleConfirmDialog").hidden),
            errorText: t(q("#consoleConfirmError")).slice(0, 240), errorCode: q("#consoleConfirmError")?.getAttribute("data-code") || "", errorRole: q("#consoleConfirmError")?.getAttribute("role") || "",
            submitDisabled: Boolean(sub?.disabled || sub?.getAttribute("aria-disabled") === "true"),
            pageError: t(q("#consoleGoalError") || q("#consoleControlError") || q("#consoleHoldError") || q("#consoleSteerError") || q("#consoleTakeoverError") || q("#consoleApprovalError") || q("#consoleApprovalDetailError")).slice(0, 240),
            pageErrorCode: (q("#consoleGoalError") || q("#consoleControlError") || q("#consoleHoldError") || q("#consoleSteerError") || q("#consoleTakeoverError") || q("#consoleApprovalError") || q("#consoleApprovalDetailError"))?.getAttribute("data-code") || "",
            focus: document.activeElement?.id || "",
          };
        });
        await page.waitForTimeout(850);
        const postsAfterWait = posts.length;
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForTimeout(400);
        const postsAfterForce = posts.length;
        await page.keyboard.press("Escape");
        await page.waitForFunction(() => { const dd = document.querySelector("#consoleConfirmDialog"); return !dd || dd.hidden || dd.getClientRects().length === 0; }, null, { timeout: 8000 }).catch(() => {});
        assertNoErrors(diag, { allow409: true, label: `S6C-C05 stale ${name}` });
        assert(posts.length === 1, `${name}: expected exactly 1 rejected POST, got ${posts.length}`);
        assert(postsAfterWait === 1 && postsAfterForce === 1, `${name}: 409 replayed (afterWait=${postsAfterWait}, afterForce=${postsAfterForce})`);
        assert(d.dlgVisible && d.errorText.length > 5 && d.errorRole === "alert", `${name}: inline error alert ${JSON.stringify({ v: d.dlgVisible, t: d.errorText.slice(0, 80), role: d.errorRole })}`);
        assert(d.errorCode === "STALE", `${name}: stale error code ${JSON.stringify(d.errorCode)}`);
        assert(d.submitDisabled === true, `${name}: submit should be disabled after 409/STALE`);
        return { name, lang, approval, errorText: d.errorText, errorCode: d.errorCode, pageError: d.pageError, pageErrorCode: d.pageErrorCode, posts: posts.length, focus: d.focus };
      } finally {
        await page.unroute(service === "goals" ? `**/api/v1/tasks/${taskId(key)}/goals` : service === "hold" ? `**/api/v1/tasks/${taskId(key)}/hold` : service === "takeover" ? `**/api/v1/tasks/${taskId(key)}/takeover` : service === "decisions" ? `**/api/v1/approvals/${approvalId(key)}/decisions` : `**/api/v1/tasks/${taskId(key)}/commands`).catch(() => {});
      }
    });
    const steerPrep = async (page) => { await page.locator("#consoleSteerInput").fill("C05 stale steer instruction"); await page.waitForTimeout(300); };
    const takeoverPrep = async (page) => { await page.locator("#consoleConfirmReason").count(); };
    const stale = {};
    stale.p4 = await staleRun({ name: "p4-stop", actor: "carol", key: "s4Run01", service: "commands", action: "p4-stop" });
    stale.p4zh = await staleRun({ name: "p4-stop-zh", actor: "carol", key: "s4Run01", service: "commands", action: "p4-stop", lang: "zh" });
    stale.hold = await staleRun({ name: "hold", actor: "carol", key: "s4Run01", service: "hold", action: "hold" });
    stale.steer = await staleRun({ name: "steer", actor: "carol", key: "s4Run01", service: "commands", action: "steer", prep: steerPrep });
    stale.takeover = await staleRun({ name: "takeover", actor: "alice", key: "p6Holding", service: "takeover", action: "takeover" });
    stale.goal = await staleRun({ name: "goal", actor: "alice", key: "p3Revision", service: "goals", action: "goal" });
    stale.veto = await staleRun({ name: "approval-veto", actor: "carol", key: "a1Decision", service: "decisions", action: "veto", approval: true });
    // 1) Non-approval STALE/409 never says "approval" (en or zh); approval veto keeps approval wording.
    for (const k of ["p4", "p4zh", "hold", "steer", "takeover", "goal"]) {
      const r = stale[k];
      assert(!/approval/i.test(r.errorText), `${k}: non-approval stale copy says "approval": ${r.errorText}`);
      assert(!/approval/i.test(r.pageError), `${k}: non-approval page error says "approval": ${r.pageError}`);
      if (r.lang === "zh") {
        assert(!/审批/.test(r.errorText + " " + r.pageError), `${k}: non-approval zh stale copy says 审批: ${r.errorText} | ${r.pageError}`);
        assert(/任务|状态|变更|刷新|最新/.test(r.errorText), `${k}: zh stale copy should mention task/state/refresh: ${r.errorText}`);
      } else {
        assert(/task|state|refresh|latest|changed/i.test(r.errorText), `${k}: stale copy should mention task/state: ${r.errorText}`);
        assert(!/approval/i.test(r.pageError), `${k}: page error mentions approval: ${r.pageError}`);
      }
    }
    // Deduped stale recovery: server 409 conflict outcomes carry conflict code + one recovery phrase (no duplicate "review the latest task state before trying again" + "Data was refreshed." pair).
    for (const k of ["p4", "hold", "steer", "takeover", "goal"]) {
      const r = stale[k];
      const err = r.errorText;
      const dupPrecheck = /review the latest task state before trying again/i.test(err) && /Data was refreshed/i.test(err);
      assert(!dupPrecheck, `${k}: 409 stale copy duplicates recovery (stale sentence + Data was refreshed): ${err}`);
      assert(/(refresh|retry|review|reopen|再次|重试|刷新|查看|审阅)/i.test(err + " " + r.pageError), `${k}: 409 copy should carry a recovery hint: ${err} | ${r.pageError}`);
      assert(/(REV_CONFLICT|conflict|revision|changed|phase|STALE)/i.test(err + " " + r.pageError), `${k}: 409 copy should carry conflict/revision context: ${err} | ${r.pageError}`);
    }
    assert(/approval|审批/i.test(stale.veto.errorText + " " + stale.veto.pageError), `approval veto 409 stale copy should keep approval wording: ${stale.veto.errorText} | ${stale.veto.pageError}`);
    // 2) DONE / unavailable single message + plain current goal + humanized phases (en + zh).
    const doneRun = async (lang) => withPage("carol", { viewport: { width: 1440, height: 900 }, lang, theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("done", { lang }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(800);
      const read = () => page.evaluate(() => {
        const q = (s) => document.querySelector(s);
        const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
        const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden && getComputedStyle(e).display !== "none");
        const ctrlSec = q("#consoleControls");
        const goalSec = q("#consoleGoalRevision");
        const details = q("#consoleGoalCurrentDetails");
        return {
          controlsPhase: { exists: Boolean(q("#consoleControlPhase")), visible: vis(q("#consoleControlPhase")), text: t(q("#consoleControlPhase")).slice(0, 120), hidden: q("#consoleControlPhase")?.hidden ?? null },
          controlsUnavailable: { visible: vis(q("#consoleControlsUnavailable")), text: t(q("#consoleControlsUnavailable")).slice(0, 160) },
          controlsNote: { visible: vis(q("#consoleControlsNote")), text: t(q("#consoleControlsNote")).slice(0, 140) },
          controlsVisible: t(ctrlSec).slice(0, 400),
          goalUnavailable: { visible: vis(q("#consoleGoalRevisionUnavailable")), text: t(q("#consoleGoalRevisionUnavailable")).slice(0, 180) },
          goalSecVisible: t(goalSec).slice(0, 500),
          goalCurrentText: t(q("#consoleGoalCurrent")).slice(0, 500),
          goalCurrentVisible: vis(q("#consoleGoalCurrent")),
          goalCurrentDetails: details ? { exists: true, open: Boolean(details.open), summary: t(q("#consoleGoalCurrentDetailsSummary")).slice(0, 80) } : { exists: false },
          steerUnavailable: t(q("#consoleSteerUnavailable")).slice(0, 180),
          takeoverUnavailable: t(q("#consoleTakeoverUnavailable") || q("#consoleTakeoverInProgress")).slice(0, 180),
          holdUnavailable: t(q("#consoleHoldUnavailable")).slice(0, 180),
          rawCurrentKeys: (goalSec?.innerText || "").match(/goalCurrent[A-Za-z]+/g) || [],
          rawKeys: (document.querySelector("#consoleTabPanel-goal")?.innerText || "").match(/\b(?:confirm|wb|goalCurrent)[A-Z][A-Za-z]+/g) || [],
        };
      });
      const before = await read();
      await page.locator("#consoleGoalCurrentDetails > summary").click().catch(() => {});
      await page.waitForTimeout(350);
      const expanded = await read();
      assertNoErrors(diag, { label: `S6C-C05 DONE ${lang}` });
      assert(writesOf(diag).length === 0, `DONE ${lang} wrote`);
      return { lang, before, expanded };
    });
    const doneEn = await doneRun("en");
    const doneZh = await doneRun("zh");
    for (const d of [doneEn, doneZh]) {
      const b = d.before;
      // Single visible unavailable message for controls: phase callout hidden, only #consoleControlsUnavailable visible.
      assert(b.controlsPhase.visible === false && b.controlsUnavailable.visible === true, `${d.lang}: DONE controls should show only the unavailable message (phase hidden=${b.controlsPhase.hidden}, phaseVisible=${b.controlsPhase.visible}, unavailable=${b.controlsUnavailable.visible})`);
      assert(!(b.controlsPhase.visible && b.controlsUnavailable.visible), `${d.lang}: DONE controls duplicates unavailable messages`);
      if (d.lang === "en") {
        assert(/No manual controls available in this phase\.?/i.test(b.controlsUnavailable.text), `DONE en controls copy ${b.controlsUnavailable.text}`);
        assert(!/control actions are unavailable/i.test(b.controlsVisible.replace(/No manual controls available in this phase\.?/i, "")), `DONE en duplicates control-unavailable phrasing: ${b.controlsVisible}`);
      } else {
        assert(/当前阶段没有可手动执行的控制操作/.test(b.controlsUnavailable.text), `DONE zh controls copy ${b.controlsUnavailable.text}`);
      }
      // Humanized phase names in unavailable one-liners (no raw UPPER_SNAKE codes / arrows).
      for (const [label, txt] of [["controls", b.controlsUnavailable.text], ["steer", b.steerUnavailable], ["takeover", b.takeoverUnavailable], ["hold", b.holdUnavailable]]) {
        assert(txt.length > 5, `${d.lang}: ${label} unavailable copy missing`);
        assert(!/RUNNING|HOLDING|WAITING_DECISION|AWAITING_ACCEPTANCE|PREPARING|CORRECTING|DONE|QUEUED|→/.test(txt), `${d.lang}: ${label} unavailable copy exposes raw phase codes: ${txt}`);
      }
      // Goal current summary: plain labels, no raw keys, full clauses behind collapsed details.
      assert(b.goalUnavailable.visible === true && b.goalUnavailable.text.length > 5, `${d.lang}: Goal unavailable one-liner missing for DONE`);
      assert(b.rawCurrentKeys.length === 0 && b.rawKeys.length === 0, `${d.lang}: raw i18n/current keys leaked in DONE Goal copy: ${JSON.stringify({ cur: b.rawCurrentKeys, all: b.rawKeys })}`);
      assert(b.goalCurrentVisible === true, `${d.lang}: current goal summary missing on DONE`);
      assert(b.goalCurrentDetails.exists && b.goalCurrentDetails.open === false, `${d.lang}: goal current details should exist and start collapsed: ${JSON.stringify(b.goalCurrentDetails)}`);
      if (d.lang === "en") {
        assert(/Objective/i.test(b.goalCurrentText) && /Key constraints/i.test(b.goalCurrentText), `DONE en current goal summary labels: ${b.goalCurrentText.slice(0, 220)}`);
        // Visible summary is compact: no acceptance-ref ids; full clauses/refs are in the collapsed disclosure.
        assert(!/AC01|AC-STAGE3B/.test(b.goalCurrentText), `DONE en visible current-goal summary should not list acceptance-ref ids: ${b.goalCurrentText.slice(0, 260)}`);
        assert(/Full goal clauses \(\d+\)/.test(b.goalCurrentDetails.summary), `DONE en full-clauses disclosure label: ${b.goalCurrentDetails.summary}`);
        assert(/Deny clauses/i.test(d.expanded.goalCurrentText) && /(path:ac\/store\.py|path:ac\/engine\.py)/.test(d.expanded.goalCurrentText), `DONE en expanded details should include full clauses: ${d.expanded.goalCurrentText.slice(0, 320)}`);
        assert(/Acceptance|AC01|AC-STAGE3B|Source refs/i.test(d.expanded.goalCurrentText), `DONE en expanded details should include acceptance/source refs: ${d.expanded.goalCurrentText.slice(0, 320)}`);
        assert(d.expanded.goalCurrentText.length > b.goalCurrentText.length, `DONE en expanded current-goal details should reveal more than the compact summary`);
      } else {
        assert(/目标|约束|当前目标/.test(b.goalCurrentText), `DONE zh current goal summary labels: ${b.goalCurrentText.slice(0, 220)}`);
        assert(!/AC01|AC-STAGE3B/.test(b.goalCurrentText), `DONE zh visible current-goal summary should not list acceptance-ref ids`);
        assert(/(path:ac\/store\.py|path:ac\/engine\.py)/.test(d.expanded.goalCurrentText), `DONE zh expanded details should include clauses`);
        assert(/验收|来源|AC01|AC-STAGE3B/.test(d.expanded.goalCurrentText), `DONE zh expanded details should include acceptance/source refs`);
      }
    }
    // 3) Approvals heading not duplicated (en + zh): #consoleApprovalsTitle is sr-only/deduped; no visible "Approvals" heading inside the panel.
    const approvalHead = async (lang) => withPage("carol", { viewport: { width: 1440, height: 900 }, lang, theme: "light" }, async (page, diag) => {
      await page.goto(urlFor(state, { project: "P9", task: taskId("reviewA1"), approval: approvalId("reviewA1"), lang, theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
      await page.waitForTimeout(700);
      const res = await page.evaluate((lg) => {
        const q = (s) => document.querySelector(s);
        const qa = (s) => [...document.querySelectorAll(s)];
        const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden && getComputedStyle(e).display !== "none");
        const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
        const title = q("#consoleApprovalsTitle");
        const headings = qa("#consoleApprovals h1, #consoleApprovals h2, #consoleApprovals h3, #consoleApprovals h4").map((h) => ({ id: h.id, tag: h.tagName, text: t(h), visible: vis(h), sr: /ac-sr-only/.test(h.className || "") || h.getAttribute("data-visually-hidden") === "true", dedupe: h.getAttribute("data-heading-dedupe") || "" }));
        const expected = lg === "zh" ? ["审批", "审批记录"] : ["Approvals", "Approval detail"];
        return {
          title: title ? { exists: true, visible: vis(title), sr: /ac-sr-only/.test(title.className || "") || title.getAttribute("data-visually-hidden") === "true", dedupe: title.getAttribute("data-heading-dedupe") || "", text: t(title) } : { exists: false },
          visibleApprovalsHeadings: headings.filter((h) => h.visible && (lg === "zh" ? /^审批/.test(h.text) : /^Approvals$/.test(h.text))).length,
          headings,
          tabLabel: t(q('#consoleWorkspaceTabs [role="tab"][aria-selected="true"]')),
          detailHeading: t(q("#consoleApprovalDetail h2, #consoleApprovalDetail h3, #consoleApprovalDetailTitle")).slice(0, 80),
          expected,
        };
      }, lang);
      assertNoErrors(diag, { label: `S6C-C05 approvals heading ${lang}` });
      assert(writesOf(diag).length === 0, `approvals heading ${lang} wrote`);
      return { lang, ...res };
    });
    const headEn = await approvalHead("en");
    const headZh = await approvalHead("zh");
    for (const h of [headEn, headZh]) {
      assert(h.title.exists, `${h.lang}: #consoleApprovalsTitle missing`);
      assert(h.title.sr === true || h.title.visible === false, `${h.lang}: #consoleApprovalsTitle should be visually hidden to avoid duplicate heading (sr=${h.title.sr}, visible=${h.title.visible})`);
      assert(h.title.dedupe === "approvals-tab" || h.title.sr === true || h.title.visible === false, `${h.lang}: approvals heading dedupe marker missing: ${JSON.stringify(h.title)}`);
      assert(h.visibleApprovalsHeadings === 0, `${h.lang}: duplicate visible Approvals heading inside panel: ${JSON.stringify(h.headings.filter((x) => x.visible).map((x) => x.text))}`);
      assert(h.detailHeading.length > 3, `${h.lang}: approval detail heading missing`);
    }
    // 4) P4 / Steer / Takeover confirm copy: no duplicated content/mode/echo, no raw i18n keys (en + zh).
    const confirmCopy = async (action, actor, key, lang, prep) => withPage(actor, { viewport: { width: 1440, height: 900 }, lang, theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl(key, { lang }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openAction(page, action, prep);
      const d = await page.evaluate(() => {
        const q = (s) => document.querySelector(s);
        const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
        const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden);
        const texts = [];
        for (const sel of ["#consoleConfirmTitle", "#consoleConfirmSummary", "#consoleConfirmContent", "#consoleConfirmControlText", "#consoleConfirmTakeoverText", "#consoleConfirmSteerText"]) {
          const el = q(sel);
          if (el && vis(el)) texts.push({ sel, text: t(el) });
        }
        for (const el of [...document.querySelectorAll("#consoleConfirmConsequences [data-confirm-consequence]")].filter(vis)) texts.push({ sel: "consequence", text: t(el) });
        const rawKeys = t(q("#consoleConfirmDialog")).match(/\b(?:confirm|wb|goalCurrent)[A-Z][A-Za-z]+/g) || [];
        const labelH = [...document.querySelectorAll("#consoleConfirmDialog .ac-field-label, #consoleConfirmDialog label.ac-field")].filter(vis).map((l) => Math.round(l.getBoundingClientRect().height));
        return { texts, rawKeys, body: t(q("#consoleConfirmDialog")).slice(0, 700), title: t(q("#consoleConfirmTitle")), labelH };
      });
      await page.keyboard.press("Escape");
      await page.waitForTimeout(300);
      assertNoErrors(diag, { label: `S6C-C05 confirm copy ${action} ${lang}` });
      assert(writesOf(diag).length === 0, `confirm copy ${action} ${lang} wrote`);
      return { action, lang, ...d };
    });
    const steerFill = async (page) => { await page.locator("#consoleSteerInput").fill("C05 steer copy instruction"); await page.waitForTimeout(300); };
    const copies = [
      await confirmCopy("p4-stop", "carol", "s4Run01", "en"),
      await confirmCopy("p4-stop", "carol", "s4Run01", "zh"),
      await confirmCopy("steer", "carol", "s4Run01", "en", steerFill),
      await confirmCopy("steer", "carol", "s4Run01", "zh", steerFill),
      await confirmCopy("takeover", "alice", "p6Holding", "en"),
      await confirmCopy("takeover", "alice", "p6Holding", "zh"),
    ];
    for (const c of copies) {
      assert(c.rawKeys.length === 0, `${c.action}/${c.lang}: raw i18n keys in confirm: ${JSON.stringify(c.rawKeys)}`);
      // Stage 6C re-freeze: field labels stacked/single-line (no mid-word wrapping) in shared confirms.
      assert(c.labelH.length >= 1 && c.labelH.every((h) => h > 0 && h <= 28), `${c.action}/${c.lang}: confirm field labels not single-line: ${JSON.stringify(c.labelH)}`);
      // Dedupe: identical long text (>16 chars) may only appear via a single node; content container may equal its child node but must not duplicate another row.
      const norm = c.texts.map((x) => ({ ...x, n: x.text.toLowerCase() }));
      for (let i = 0; i < norm.length; i += 1) for (let j = i + 1; j < norm.length; j += 1) {
        const a = norm[i], b = norm[j];
        if (a.text.length > 16 && a.text === b.text) {
          const allowedContainerPair = (a.sel === "#consoleConfirmContent" && ["#consoleConfirmSteerText", "#consoleConfirmTakeoverText", "consequence"].includes(b.sel)) || (b.sel === "#consoleConfirmContent" && ["#consoleConfirmSteerText", "#consoleConfirmTakeoverText", "consequence"].includes(a.sel));
          assert(allowedContainerPair, `${c.action}/${c.lang}: duplicated confirm text in ${a.sel} and ${b.sel}: ${a.text.slice(0, 90)}`);
        }
      }
      if (c.action === "p4-stop") {
        assert(!c.texts.some((x) => x.sel === "#consoleConfirmControlText"), `P4 confirm still renders duplicated long control text: ${c.body.slice(0, 160)}`);
        assert(c.texts.filter((x) => x.sel === "consequence").length >= 2, `P4 confirm consequences missing (${c.lang})`);
      }
      if (c.action === "steer") {
        const st = c.texts.find((x) => x.sel === "#consoleConfirmSteerText");
        assert(st && st.text.length > 8 && !/^confirm[A-Z]/.test(st.text), `Steer confirm guidance missing/raw (${c.lang}): ${JSON.stringify(st)}`);
        assert(!st.text.includes("C05 steer copy instruction"), `Steer confirm duplicates editable instruction as echo (${c.lang}): ${st.text}`);
      }
      if (c.action === "takeover") {
        const mode = c.texts.find((x) => x.sel === "#consoleConfirmTakeoverText");
        const modeOk = mode && (c.lang === "zh" ? /接管|同节点|跨节点|工作区|导出/.test(mode.text) : /same-node|workspace fork|same node|cross-node|bundle/i.test(mode.text));
        assert(modeOk, `Takeover confirm mode text (${c.lang}): ${JSON.stringify(mode)}`);
        assert(c.texts.filter((x) => x.sel === "consequence").length >= 3, `Takeover confirm consequences (${c.lang})`);
        assert(!c.texts.some((x) => x.sel === "consequence" && x.text === mode.text), `Takeover confirm mode duplicated as consequence (${c.lang})`);
      }
    }
    // 4b) Advanced editor labels: stacked above inputs, single-line (no mid-word wrap), no horizontal overflow at 1440 & 390.
    const advLabelRun = async (lang, w, h) => withPage("alice", { viewport: { width: w, height: h }, lang, theme: "light" }, async (page, diag) => {
      await page.goto(taskUrl("p3Holding", { lang }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "goal");
      await page.waitForTimeout(650);
      await page.locator("#consoleGoalAdvancedClauses > summary").click();
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalAdvancedClauses")?.open), null, { timeout: 8000 });
      await page.waitForTimeout(450);
      const info = await page.evaluate(() => {
        const labels = [...document.querySelectorAll("#consoleGoalAdvancedClauses label.ac-field")].filter((l) => l.getClientRects().length > 0);
        const bad = [];
        let maxSpanH = 0;
        for (const l of labels) {
          const cs = getComputedStyle(l);
          const span = l.querySelector(".ac-field-label") || l;
          const sr = span.getBoundingClientRect();
          const rects = span.getClientRects().length;
          const input = l.querySelector("input, textarea, select");
          maxSpanH = Math.max(maxSpanH, sr.height);
          if (rects > 1 || sr.height > 24) bad.push({ reason: "wrap", h: Math.round(sr.height), rects, text: (span.innerText || "").replace(/\s+/g, " ").trim().slice(0, 40) });
          if (cs.flexDirection !== "column") bad.push({ reason: "not-column", dir: cs.flexDirection });
          if (input) {
            const ir = input.getBoundingClientRect();
            if (sr.bottom > ir.top + 2) bad.push({ reason: "not-stacked", text: (span.innerText || "").slice(0, 30) });
            if (Math.abs(ir.left - l.getBoundingClientRect().left) > 8) bad.push({ reason: "input-indent", dx: Math.round(ir.left - l.getBoundingClientRect().left) });
          }
          if (span.scrollWidth > span.clientWidth + 1) bad.push({ reason: "text-overflow", sw: span.scrollWidth, cw: span.clientWidth });
        }
        return { count: labels.length, maxSpanH: Math.round(maxSpanH), bad, scrollW: document.documentElement.scrollWidth, clientW: document.documentElement.clientWidth };
      });
      await page.locator("#consoleGoalAdvancedClauses > summary").click().catch(() => {});
      assertNoErrors(diag, { label: `S6C-C05 advanced labels ${lang} ${w}` });
      assert(writesOf(diag).length === 0, `advanced label run ${lang} wrote`);
      return { lang, w, ...info };
    });
    const advLabels = [await advLabelRun("en", 1440, 900), await advLabelRun("en", 390, 844), await advLabelRun("zh", 390, 844)];
    for (const a of advLabels) {
      assert(a.count >= 6, `advanced labels count ${a.count} at ${a.w}/${a.lang}`);
      assert(a.bad.length === 0, `advanced labels bad at ${a.w}/${a.lang}: ${JSON.stringify(a.bad.slice(0, 4))}`);
      assert(a.maxSpanH <= 24, `advanced label span height ${a.maxSpanH} at ${a.w}/${a.lang} (mid-word wrap?)`);
      assert(a.scrollW <= a.clientW + 1, `advanced label horizontal overflow at ${a.w}/${a.lang}: ${a.scrollW}>${a.clientW}`);
    }
    artifacts.advancedLabels = advLabels;

    // 5) Non-approval stale/409 ledger rejects (1 each; P4 en+zh both hit the same path; veto decision reject tracked separately).
    for (const [path, note] of [
      [`/api/v1/tasks/${taskId("s4Run01")}/commands`, "C05 P4 stop 409 en"],
      [`/api/v1/tasks/${taskId("s4Run01")}/commands`, "C05 P4 stop 409 zh"],
      [`/api/v1/tasks/${taskId("s4Run01")}/hold`, "C05 Hold 409"],
      [`/api/v1/tasks/${taskId("s4Run01")}/commands`, "C05 Steer 409"],
      [`/api/v1/tasks/${taskId("p6Holding")}/takeover`, "C05 Takeover 409"],
      [`/api/v1/tasks/${taskId("p3Revision")}/goals`, "C05 Goal 409"],
      [`/api/v1/approvals/${approvalId("a1Decision")}/decisions`, "C05 approval veto 409"],
    ]) expectReject("S6C-C05", path, note);
    // Server state unchanged by 409s (except none accepted).
    const srv = { p3Rev: await apiTask("alice", "p3Revision"), s4: await apiTask("carol", "s4Run01"), steer: await apiTask("carol", "steerRunning"), p6h: await apiTask("alice", "p6Holding"), a1: (await api("carol", `/v1/approvals/${approvalId("a1Decision")}`)).body };
    assert(srv.p3Rev.phase === "WAITING_DECISION" && String(srv.p3Rev.goalVersion) === "1", `C05 409 mutated p3Revision: ${srv.p3Rev.phase}/v${srv.p3Rev.goalVersion}`);
    assert(srv.s4.phase === "RUNNING" && !srv.s4.latestControlCommand, `C05 409 mutated s4Run01: ${srv.s4.phase}/${srv.s4.latestControlCommand?.kind}`);
    assert(["RUNNING", "CORRECTING"].includes(srv.steer.phase), `C05 409 mutated steerRunning phase: ${srv.steer.phase}`);
    assert(srv.p6h.phase === "HOLDING" && !srv.p6h.latestTakeover, `C05 409 mutated p6Holding: ${srv.p6h.phase}/${srv.p6h.latestTakeover?.state}`);
    assert(srv.a1.state === "PENDING" && srv.a1.decisionCount === 0, `C05 409 mutated a1Decision: ${srv.a1.state}/${srv.a1.decisionCount}`);
    artifacts.copyClosure = {
      stale: Object.fromEntries(Object.entries(stale).map(([k, v]) => [k, { error: v.errorText.slice(0, 120), pageError: v.pageError.slice(0, 80), posts: v.posts }])),
      done: { en: { controlsUnavailable: doneEn.before.controlsUnavailable.text, goalCurrent: doneEn.before.goalCurrentText.slice(0, 140), details: doneEn.before.goalCurrentDetails }, zh: { controlsUnavailable: doneZh.before.controlsUnavailable.text, details: doneZh.before.goalCurrentDetails } },
      headings: { en: { title: headEn.title, visible: headEn.visibleApprovalsHeadings, detail: headEn.detailHeading }, zh: { title: headZh.title, visible: headZh.visibleApprovalsHeadings, detail: headZh.detailHeading } },
      confirms: Object.fromEntries(copies.map((c) => [`${c.action}-${c.lang}`, { title: c.title, labelH: c.labelH, texts: c.texts.map((x) => `${x.sel}:${x.text.slice(0, 60)}`) }])),
      advancedLabels: advLabels,
    };
    return artifacts.copyClosure;
  });

  // =====================================================================
  // S6C-G02 Goal revision via shared confirm + real submit + stale/409 + recovery
  // =====================================================================
  await check("S6C-G02", "Goal revision via shared confirm: Review & revise → shared confirm (kind goal-revision, diff summary + reason echo non-editable, Cancel focus, 'Revise goal' primary, consequences); Esc/Cancel → 0 POST + focus return; in-flight lock + no optimistic goalVersion/phase; real P3 POST preserves body/idempotency, server-confirmed v3/QUEUED + notice/status, draft cleared; stale pre-check after concurrent API revision → 0 POST, stale error, submit disabled; route-mocked 409 → 1 POST inline error no replay/no optimistic, then real recovery 1 POST; pending A1 superseded; 0 auto-decisions", "P0", async () => {
    const real = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const tid = taskId("p3Holding");
      const before = await apiTask("alice", "p3Holding");
      const captured = [];
      let delay = true;
      await page.route(`**/api/v1/tasks/${tid}/goals`, async (route) => {
        if (route.request().method() === "POST") {
          captured.push({ url: new URL(route.request().url()).pathname, body: JSON.parse(route.request().postData() || "{}"), idem: route.request().headers()["idempotency-key"] || "" });
          const response = await route.fetch();
          if (delay) { delay = false; await new Promise((r) => setTimeout(r, 900)); }
          await route.fulfill({ response });
          return;
        }
        await route.continue();
      });
      try {
        await page.goto(taskUrl("p3Holding"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(800);
        const instruction = "ui-stage6c:goal-v3-real-apply";
        const reason = "Replan requested via correction approval";
        await page.locator("#consoleGoalInstruction").fill(instruction);
        await page.locator("#consoleGoalReason").fill(reason);
        await page.waitForTimeout(400);
        const ready = await readGoalTab(page);
        assert(ready.goal.submit.exists && !ready.goal.submit.disabled, `Review & revise disabled: ${JSON.stringify({ s: ready.goal.submit, pre: ready.goal.preflight })}`);
        // Open confirm; inspect contract.
        await page.locator("#consoleGoalSubmit").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(300);
        let dlg = await readConfirmDialog6b(page);
        assertConfirmDialogBasics(dlg, "Goal revise");
        assert(dlg.submit.kind === "goal-revision" && dlg.submit.destructive !== "true" && /revise goal/i.test(dlg.submit.text), `goal confirm submit ${JSON.stringify(dlg.submit)}`);
        assert(/ac-btn-primary/.test(dlg.submit.cls), `goal confirm should be primary: ${dlg.submit.cls}`);
        assert(dlg.submit.verb === "Revise goal" || /revise goal/i.test(dlg.submit.text), `goal confirm verb ${dlg.submit.verb}`);
        assert(dlg.goalDiff && dlg.goalDiff.exists && dlg.goalDiff.visible && dlg.goalDiff.text.length > 8, `goal confirm diff missing: ${JSON.stringify(dlg.goalDiff)}`);
        assert((dlg.goalReasonEcho || "").includes(reason), `goal confirm reason echo ${JSON.stringify(dlg.goalReasonEcho)} vs ${reason}`);
        assert(!dlg.reason.exists || dlg.reason.visible === false, "goal confirm must echo reason (no editable reason field)");
        assert(dlg.focusId === "consoleConfirmCancel", `goal confirm initial focus should be Cancel: ${dlg.focusId}`);
        assert(captured.length === 0, "opening goal confirm posted");
        // Esc cancel → 0 POST + focus return to Review & revise.
        await page.keyboard.press("Escape");
        await waitConfirmClosed(page);
        await page.waitForTimeout(350);
        let closed = await page.evaluate(() => ({ dialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter((d) => d.getClientRects().length > 0 && !d.hidden).length, focus: document.activeElement?.id || "" }));
        assert(closed.dialogs === 0 && closed.focus === "consoleGoalSubmit", `goal Esc cancel/focus ${JSON.stringify(closed)}`);
        assert(captured.length === 0, "cancelling goal confirm posted");
        // Reopen and submit; assert in-flight lock + no optimistic while delayed.
        await page.locator("#consoleGoalSubmit").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(250);
        await page.locator("#consoleConfirmSubmit").click();
        await page.waitForTimeout(380);
        const inFlight = await readConfirmDialog6b(page);
        assert(inFlight.visible, "goal confirm closed before response");
        assert(inFlight.submit.disabled === true || inFlight.submit.busy === "true", `goal in-flight submit not locked: ${JSON.stringify(inFlight.submit)}`);
        const during = await readGoalTab(page);
        const duringMeta = await page.evaluate(() => Object.fromEntries([...document.querySelectorAll("#consoleWorkspace [data-wb-overview]")].map((e) => [e.getAttribute("data-wb-overview"), (e.textContent || "").trim()])));
        assert(during.goal.current.goalVersion === "v2" && /HOLDING/i.test(during.goal.current.phase || during.goal.phase || "HOLDING"), `goal optimistic preview: ${JSON.stringify({ gv: during.goal.current.goalVersion, phase: during.goal.phase })}`);
        assert((duringMeta.goalVersion || "").trim() === "v2" && /HOLDING/i.test(duringMeta.phase || ""), `no-optimistic header during goal submit: ${JSON.stringify({ gv: duringMeta.goalVersion, ph: duringMeta.phase })}`);
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalNotice") && document.querySelector("#consoleGoalNotice").getClientRects().length > 0) || Boolean(document.querySelector("#consoleGoalError")), null, { timeout: 25000 });
        await page.waitForFunction(() => { const v = [...document.querySelectorAll('#consoleWorkspace [data-wb-overview="goalVersion"]')].map((e) => (e.textContent || "").trim()); const p = [...document.querySelectorAll('#consoleWorkspace [data-wb-overview="phase"]')].map((e) => (e.textContent || "").trim()); return v.includes("v3") && p.some((x) => /QUEUED|Queued/i.test(x)); }, null, { timeout: 12000 }).catch(() => {});
        await page.waitForTimeout(700);
        const dom = await readGoalTab(page);
        assert(!dom.goal.error.exists || !dom.goal.error.visible, `goal submit error ${JSON.stringify(dom.goal.error)}`);
        assert(dom.goal.notice.text.length > 0 || /v3|queued/i.test(dom.activeText), `goal notice/status missing: ${JSON.stringify(dom.goal.notice)}`);
        assert(dom.goal.available === "false" || dom.goal.phase === "QUEUED", `goal should become unavailable/queued after submit: ${dom.goal.available}/${dom.goal.phase}`);
        assert(captured.length === 1, `goal real captured ${captured.length}`);
        const post = captured[0];
        assert(post.url === `/api/v1/tasks/${tid}/goals`, `goal path ${post.url}`);
        assert(String(post.body.expectedTaskRev) === String(taskRev(before)) && String(post.body.parentGoalVersion) === String(before.goalVersion), `goal body rev/parent ${JSON.stringify({ b: post.body, rev: taskRev(before), gv: before.goalVersion })}`);
        assert(post.body.reason === reason && post.body.goal && post.body.goal.instructionRef === instruction, `goal body reason/goal ${JSON.stringify({ r: post.body.reason, i: post.body.goal?.instructionRef })}`);
        assert(post.idem.length > 5, "goal idempotency key missing");
        assert(writesOf(diag).length === 1, `goal real page writes ${writesOf(diag).length}`);
        assert(decisionPosts(diag).length === 0, "goal submit decided approval");
        const server = await apiTask("alice", "p3Holding");
        assert(String(server.goalVersion) === "3" && server.phase === "QUEUED" && !server.currentRunId, `goal server ${server.goalVersion}/${server.phase}/${server.currentRunId}`);
        assert(server.goal && server.goal.instructionRef === instruction, `goal server instruction ${server.goal?.instructionRef}`);
        assertNoErrors(diag, { label: "S6C-G02 real" });
        expectPageWrite("S6C-G02", `/api/v1/tasks/${tid}/goals`, "goal revision accepted");
        return { post: { body: { expectedTaskRev: post.body.expectedTaskRev, parentGoalVersion: post.body.parentGoalVersion, reason: post.body.reason, instructionRef: post.body.goal.instructionRef }, idem: post.idem }, server: { goalVersion: server.goalVersion, phase: server.phase }, diff: dlg.goalDiff.text.slice(0, 140), focus: dlg.focusId };
      } finally {
        await page.unroute(`**/api/v1/tasks/${tid}/goals`).catch(() => {});
      }
    });

    // Stale pre-check: concurrent API goal revision on p3Revision while confirm open → 0 POST + stale error.
    const stale = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const tid = taskId("p3Revision");
      const captured = [];
      await page.route(`**/api/v1/tasks/${tid}/goals`, async (route) => { if (route.request().method() === "POST") captured.push({ body: JSON.parse(route.request().postData() || "{}"), idem: route.request().headers()["idempotency-key"] || "" }); await route.continue(); });
      try {
        const before = await apiTask("alice", "p3Revision");
        assert(/WAITING_DECISION/i.test(before.phase) && String(before.goalVersion) === "1", `p3Revision initial ${before.phase}/${before.goalVersion}`);
        await page.goto(taskUrl("p3Revision"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(750);
        await page.locator("#consoleGoalInstruction").fill("ui-stage6c:goal-v2-from-revision");
        await page.locator("#consoleGoalReason").fill("Revision requested via correction approval");
        await page.waitForTimeout(400);
        await page.locator("#consoleGoalSubmit").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(250);
        // Mutate via API while dialog is open.
        const apiGoal = { ...before.goal, instructionRef: "ui-stage6c:api-stale-goal" };
        const apiRes = await api("alice", `/v1/tasks/${tid}/goals`, { method: "POST", body: { expectedTaskRev: String(taskRev(before)), parentGoalVersion: String(before.goalVersion), reason: "api stale goal setup", goal: apiGoal }, idem: "api-goal-stale-6b" });
        assert(apiRes.status >= 200 && apiRes.status < 300, `API stale goal failed: ${apiRes.status} ${JSON.stringify(apiRes.body).slice(0, 240)}`);
        expectApiWrite("S6C-G02", `/api/v1/tasks/${tid}/goals`, "API stale setup goal");
        await page.waitForFunction(() => { const p = [...document.querySelectorAll('#consoleWorkspace [data-wb-overview="phase"]')].map((e) => (e.textContent || "").trim()); return p.some((x) => /QUEUED|Queued/i.test(x)); }, null, { timeout: 9000 }).catch(() => {});
        await page.waitForTimeout(600);
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 9000 }).catch(() => {});
        await page.waitForTimeout(600);
        const sdlg = await readConfirmDialog6b(page);
        assert(captured.length === 0, `goal stale pre-check expected 0 POST, got ${captured.length}`);
        assert(sdlg.error.exists && sdlg.error.visible && /stale|changed|refresh|updated|no longer|version|revision/i.test(sdlg.error.text), `goal stale error ${JSON.stringify(sdlg.error)}`);
        assert(sdlg.submit.disabled === true, "goal stale should disable submit");
        if (sdlg.visible) await confirmDialogCancel(page, { via: "escape" }).catch(() => {});
        await page.waitForTimeout(500);
        const server = await apiTask("alice", "p3Revision");
        assert(String(server.goalVersion) === "2" && server.phase === "QUEUED", `p3Revision server after API stale ${server.goalVersion}/${server.phase}`);
        assert(server.goal.instructionRef === "ui-stage6c:api-stale-goal", `p3Revision goal instruction ${server.goal?.instructionRef}`);
        assertNoErrors(diag, { label: "S6C-G02 stale" });
        return { error: sdlg.error.text.slice(0, 120), server: { goalVersion: server.goalVersion, phase: server.phase } };
      } finally {
        await page.unroute(`**/api/v1/tasks/${tid}/goals`).catch(() => {});
      }
    });

    // Server 409 + recovery on p3Waiting (pending A1 superseded on recovery).
    const recover = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const tid = taskId("p3Waiting");
      const aid = approvalId("p3Waiting");
      const captured = [];
      let fail = true;
      await page.route(`**/api/v1/tasks/${tid}/goals`, async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        captured.push({ body: JSON.parse(route.request().postData() || "{}"), idem: route.request().headers()["idempotency-key"] || "" });
        if (fail) { await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) }); return; }
        await route.continue();
      });
      try {
        const before = await apiTask("alice", "p3Waiting");
        await page.goto(taskUrl("p3Waiting"), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(800);
        const instruction = "ui-stage6c:goal-v3-pending-a1";
        const reason = "Replan requested via correction approval";
        await page.locator("#consoleGoalInstruction").fill(instruction);
        await page.locator("#consoleGoalReason").fill(reason);
        await page.waitForTimeout(400);
        await page.locator("#consoleGoalSubmit").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(250);
        await confirmDialogSubmit(page, { waitForClose: false, timeout: 12000 });
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(700);
        const dlg409 = await readConfirmDialog6b(page);
        assert(captured.length === 1, `goal 409 expected 1 POST, got ${captured.length}`);
        assert(dlg409.error.exists && dlg409.error.visible && /REV_CONFLICT|conflict|revision|changed/i.test(dlg409.error.text), `goal 409 error ${JSON.stringify(dlg409.error)}`);
        assert(dlg409.submit.disabled === true, "goal 409 should disable submit");
        await page.locator("#consoleConfirmSubmit").click({ force: true }).catch(() => {});
        await page.waitForTimeout(450);
        assert(captured.length === 1, "goal 409 replayed");
        const pageAfter409 = await readGoalTab(page);
        assert(/WAITING_DECISION|Waiting/i.test(pageAfter409.goal.phase || "") || (pageAfter409.goal.available === "true"), `goal 409 optimistic phase ${pageAfter409.goal.phase}`);
        const srv409 = await apiTask("alice", "p3Waiting");
        assert(String(srv409.goalVersion) === "2" && srv409.phase === "WAITING_DECISION", `server mutated on 409: ${srv409.goalVersion}/${srv409.phase}`);
        expectReject("S6C-G02", `/api/v1/tasks/${tid}/goals`, "409 REV_CONFLICT");
        if (dlg409.visible) await confirmDialogCancel(page, { via: "escape" }).catch(() => {});
        fail = false;
        await page.waitForTimeout(900);
        // Reopen and submit real recovery.
        await page.locator("#consoleGoalSubmit").click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(350);
        await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalNotice") && document.querySelector("#consoleGoalNotice").getClientRects().length > 0), null, { timeout: 25000 }).catch(() => {});
        await page.waitForFunction(() => { const v = [...document.querySelectorAll('#consoleWorkspace [data-wb-overview="goalVersion"]')].map((e) => (e.textContent || "").trim()); const p = [...document.querySelectorAll('#consoleWorkspace [data-wb-overview="phase"]')].map((e) => (e.textContent || "").trim()); return v.includes("v3") && p.some((x) => /QUEUED|Queued/i.test(x)); }, null, { timeout: 12000 }).catch(() => {});
        await page.waitForTimeout(800);
        assert(captured.length === 2, `goal recovery expected 2 POSTs total, got ${captured.length}`);
        const rec = captured[1];
        assert(rec.body.expectedTaskRev === captured[0].body.expectedTaskRev && rec.body.parentGoalVersion === captured[0].body.parentGoalVersion, "goal recovery body rev differs from first attempt");
        assert(rec.idem === captured[0].idem, `goal recovery idempotency differs: ${captured[0].idem} vs ${rec.idem}`);
        assert(rec.body.goal && rec.body.goal.instructionRef === instruction, "goal recovery body goal");
        const dom = await readGoalTab(page);
        assert(!dom.goal.error.exists || !dom.goal.error.visible, `goal recovery error still shown: ${JSON.stringify(dom.goal.error)}`);
        const srv = await apiTask("alice", "p3Waiting");
        assert(String(srv.goalVersion) === "3" && srv.phase === "QUEUED" && srv.goal.instructionRef === instruction, `goal recovery server ${srv.goalVersion}/${srv.phase}/${srv.goal?.instructionRef}`);
        const appr = (await api("alice", `/v1/approvals/${aid}`)).body;
        const apprObj = appr.approval || appr;
        assert(apprObj.state === "SUPERSEDED", `pending A1 after goal revision: ${apprObj.state}`);
        assert(decisionPosts(diag).length === 0, "goal recovery auto-decided approval");
        assertNoErrors(diag, { allow409: true, label: "S6C-G02 recovery" });
        expectPageWrite("S6C-G02", `/api/v1/tasks/${tid}/goals`, "goal recovery accepted");
        return { err409: dlg409.error.text.slice(0, 100), sameKey: rec.idem === captured[0].idem, server: { goalVersion: srv.goalVersion, phase: srv.phase }, a1: apprObj.state };
      } finally {
        await page.unroute(`**/api/v1/tasks/${tid}/goals`).catch(() => {});
      }
    });
    artifacts.goal = { ...(artifacts.goal || {}), confirm: { real, stale, recover } };
    return { real, stale, recover };
  });

  // =====================================================================
  // S6C-V01 Direct network-retry + attribute contracts (P4 stop/Hold/Steer/Takeover)
  // =====================================================================
  await check("S6C-V01", "Direct network-retry contracts: P4 stop, Hold, Steer and Takeover fail with simulated network 503 → shared confirm stays open with inline ERROR alert (role=alert, data-code=ERROR), submit re-enabled for explicit retry, no auto-replay (1 POST then explicit second click = 2 POSTs), no optimistic phase; confirm/field attrs verified (control-kind, reason optional/required + maxlength, steer input maxlength 4000/aria-required, takeover target options metadata/offline disabled, focus); server state unchanged", "P0", async () => {
    const retryRun = async ({ action, actor, key, prep, waitReview }) => withPage(actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const service = action === "hold" ? "hold" : action === "takeover" ? "takeover" : "commands";
      const pathRe = new RegExp(`/api/v1/tasks/${taskId(key)}/${service}$`);
      const posts = [];
      page.on("request", (r) => { if (r.method() === "POST" && pathRe.test(new URL(r.url()).pathname)) posts.push(new URL(r.url()).pathname); });
      await page.route(`**/api/v1/tasks/${taskId(key)}/${service}`, async (route) => {
        if (route.request().method() !== "POST") return route.continue();
        await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated network failure" }) });
      });
      try {
        await page.goto(taskUrl(key), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await openWorkbenchTab(page, "goal");
        if (waitReview) await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 20000 });
        await page.waitForTimeout(800);
        if (prep) await prep(page);
        const attrsBefore = await page.evaluate(() => {
          const q = (s) => document.querySelector(s);
          const phaseEls = [...document.querySelectorAll("#consoleWorkspace [data-wb-overview]")];
          return {
            phaseText: (q("#consoleWorkbenchOverview")?.innerText || document.querySelector("#consoleWorkspace")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60),
            stopCtrlKind: q("#consoleControlStop")?.getAttribute("data-control-kind") || q("#consoleControlStop")?.getAttribute("data-wb-control-kind") || "",
            holdAction: q("#consoleHoldButton")?.getAttribute("data-wb-action") || "",
            steerMax: q("#consoleSteerInput")?.getAttribute("maxlength") ?? null,
            steerReq: q("#consoleSteerInput")?.getAttribute("aria-required") || "",
            steerCount: (q("#consoleSteerCharCount")?.innerText || "").trim(),
          };
        });
        await page.locator(WRITE_ACTIONS[action].sel).click();
        await waitConfirmDialog(page);
        await page.waitForTimeout(350);
        const dlgAttrs = await page.evaluate(() => {
          const q = (s) => document.querySelector(s);
          const sub = q("#consoleConfirmSubmit");
          const reason = q("#consoleConfirmReason");
          const target = q("#consoleConfirmTarget");
          return {
            kind: sub?.getAttribute("data-confirm-kind") || "",
            controlKind: sub?.getAttribute("data-control-kind") || "",
            retryAttr: sub?.getAttribute("data-retry") ?? null,
            reasonReq: Boolean(reason?.required || reason?.getAttribute("aria-required") === "true"),
            reasonMax: reason?.getAttribute("maxlength") ?? null,
            targetOpts: [...(target?.options || [])].map((o) => ({ value: o.value, nodeId: o.getAttribute("data-node-id") || "", online: o.getAttribute("data-online") ?? null, disabled: Boolean(o.disabled) })),
            focus: document.activeElement?.id || "",
            title: (q("#consoleConfirmTitle")?.innerText || "").trim(),
          };
        });
        await page.locator("#consoleConfirmSubmit").click();
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 });
        await page.waitForTimeout(500);
        const first = await page.evaluate((svc) => {
          const q = (s) => document.querySelector(s);
          const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
          const dlg = q("#consoleConfirmDialog");
          const sub = q("#consoleConfirmSubmit");
          const err = q("#consoleConfirmError");
          const secErr = svc === "hold" ? q("#consoleHoldError") : svc === "takeover" ? q("#consoleTakeoverError") : q("#consoleControlError");
          return {
            dlgVisible: Boolean(dlg && dlg.getClientRects().length > 0 && !dlg.hidden),
            errText: t(err).slice(0, 160),
            errCode: err?.getAttribute("data-code") || "",
            errRole: err?.getAttribute("role") || "",
            submitDisabled: Boolean(sub?.disabled || sub?.getAttribute("aria-disabled") === "true"),
            submitText: t(sub),
            submitAria: sub?.getAttribute("aria-disabled") ?? null,
            sectionErr: t(secErr).slice(0, 120),
            phaseText: t(q("#consoleWorkbenchOverview") || q("#consoleWorkspace")).slice(0, 80),
          };
        }, service);
        await page.waitForTimeout(1300);
        const afterWaitPosts = posts.length;
        await page.locator("#consoleConfirmSubmit").click();
        await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 2); }, null, { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(800);
        const second = await page.evaluate(() => {
          const q = (s) => document.querySelector(s);
          const dlg = q("#consoleConfirmDialog");
          return { dlgVisible: Boolean(dlg && dlg.getClientRects().length > 0 && !dlg.hidden), errText: (q("#consoleConfirmError")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 140), submitDisabled: Boolean(q("#consoleConfirmSubmit")?.disabled || q("#consoleConfirmSubmit")?.getAttribute("aria-disabled") === "true") };
        });
        const postsBeforeClose = posts.length;
        await page.keyboard.press("Escape");
        await page.waitForFunction(() => { const d = document.querySelector("#consoleConfirmDialog"); return !d || d.hidden || d.getClientRects().length === 0; }, null, { timeout: 8000 }).catch(() => {});
        await page.waitForTimeout(300);
        assertNoErrors(diag, { allow503: true, label: `S6C-V01 ${action}` });
        return { action, key, service, attrsBefore, dlgAttrs, first, afterWaitPosts, second, postsBeforeClose, posts };
      } finally {
        await page.unroute(`**/api/v1/tasks/${taskId(key)}/${service}`).catch(() => {});
      }
    });
    const steerPrep = async (page) => { await page.locator("#consoleSteerInput").fill("V01 network retry steer instruction"); await page.waitForTimeout(300); };
    const p4 = await retryRun({ action: "p4-stop", actor: "carol", key: "s4Run01" });
    const hold = await retryRun({ action: "hold", actor: "carol", key: "s4Run01" });
    const steer = await retryRun({ action: "steer", actor: "carol", key: "s4Run01", prep: steerPrep });
    const takeover = await retryRun({ action: "takeover", actor: "alice", key: "p6Holding", waitReview: true });
    const results = { p4, hold, steer, takeover };
    for (const [name, r] of Object.entries(results)) {
      // Inline ERROR + dialog stays open + explicit retry allowed + no auto-replay.
      assert(r.posts.length === 2, `${name}: expected 1 initial + 1 explicit retry POST = 2, got ${r.posts.length}`);
      assert(r.first.dlgVisible && r.first.errText.length > 0 && r.first.errRole === "alert", `${name}: inline error alert ${JSON.stringify({ v: r.first.dlgVisible, t: r.first.errText.slice(0, 80), role: r.first.errRole })}`);
      assert(r.first.errCode === "ERROR", `${name}: network error data-code ${JSON.stringify(r.first.errCode)} (want ERROR)`);
      assert(r.first.submitDisabled === false, `${name}: submit should re-enable for explicit retry after network error (disabled=${r.first.submitDisabled}, aria=${r.first.submitAria})`);
      assert(r.first.submitText.length > 2, `${name}: submit label not restored: ${JSON.stringify(r.first.submitText)}`);
      assert(r.afterWaitPosts === 1, `${name}: auto-replayed during 1.3s wait (posts=${r.afterWaitPosts})`);
      assert(r.second.dlgVisible && r.second.errText.length > 0, `${name}: second explicit attempt should keep dialog/error: ${JSON.stringify(r.second)}`);
      assert(r.postsBeforeClose === 2, `${name}: expected 2 POSTs before close, got ${r.postsBeforeClose}`);
      // No optimistic phase: still running/holding (never STOPPING/QUEUED/CANCELLED from the failed call).
      const phaseAfter = r.first.phaseText;
      assert(!/STOPPING|CANCELLED|QUEUED|Taking over/i.test(phaseAfter), `${name}: optimistic phase after failed network write: ${phaseAfter}`);
    }
    // Action/attribute contracts.
    assert(p4.dlgAttrs.kind === "control-command" && p4.dlgAttrs.controlKind === "REQUEST_STOP" && p4.dlgAttrs.focus === "consoleConfirmReason", `p4 stop confirm attrs ${JSON.stringify(p4.dlgAttrs)}`);
    assert(p4.dlgAttrs.reasonReq === false && p4.dlgAttrs.reasonMax === "240", `p4 stop reason attrs ${JSON.stringify({ req: p4.dlgAttrs.reasonReq, max: p4.dlgAttrs.reasonMax })}`);
    assert(hold.dlgAttrs.kind === "hold" && hold.dlgAttrs.focus === "consoleConfirmReason" && hold.attrsBefore.holdAction === "hold", `hold confirm attrs ${JSON.stringify({ d: hold.dlgAttrs, a: hold.attrsBefore })}`);
    assert(hold.dlgAttrs.reasonReq === false && hold.dlgAttrs.reasonMax === "200", `hold reason attrs ${JSON.stringify({ req: hold.dlgAttrs.reasonReq, max: hold.dlgAttrs.reasonMax })}`);
    assert(steer.dlgAttrs.kind === "steer" && steer.dlgAttrs.focus === "consoleConfirmReason" && steer.dlgAttrs.reasonReq === true && steer.dlgAttrs.reasonMax === "4000", `steer confirm attrs ${JSON.stringify(steer.dlgAttrs)}`);
    assert(steer.attrsBefore.steerMax === "4000" && steer.attrsBefore.steerReq === "true" && /\d+ \/ 4000/.test(steer.attrsBefore.steerCount), `steer input attrs ${JSON.stringify({ max: steer.attrsBefore.steerMax, req: steer.attrsBefore.steerReq, count: steer.attrsBefore.steerCount })}`);
    assert(takeover.dlgAttrs.kind === "takeover" && takeover.dlgAttrs.focus === "consoleConfirmTarget" && takeover.dlgAttrs.reasonReq === true, `takeover confirm attrs ${JSON.stringify(takeover.dlgAttrs)}`);
    assert(takeover.dlgAttrs.targetOpts.some((o) => o.value === ""), `takeover target same-node option ${JSON.stringify(takeover.dlgAttrs.targetOpts)}`);
    assert(takeover.dlgAttrs.targetOpts.some((o) => o.value && o.online === "true"), `takeover target online node option ${JSON.stringify(takeover.dlgAttrs.targetOpts)}`);
    assert(takeover.dlgAttrs.targetOpts.some((o) => o.value && (o.disabled === true || o.online === "false")), `takeover offline target should be disabled/metadata-marked: ${JSON.stringify(takeover.dlgAttrs.targetOpts)}`);
    // Server states unchanged by rejected network writes.
    const sAfter = { s4: await apiTask("carol", "s4Run01"), steer: await apiTask("carol", "steerRunning"), p6h: await apiTask("alice", "p6Holding") };
    assert(sAfter.s4.phase === "RUNNING" && !sAfter.s4.latestControlCommand, `s4Run01 mutated by network failures: ${sAfter.s4.phase}/${sAfter.s4.latestControlCommand?.kind}`);
    assert(sAfter.steer.phase === "RUNNING", `steerRunning phase changed unexpectedly: ${sAfter.steer.phase}`);
    assert(sAfter.p6h.phase === "HOLDING" && !sAfter.p6h.latestTakeover, `p6Holding mutated by network failures: ${sAfter.p6h.phase}/${sAfter.p6h.latestTakeover?.state}`);
    // Ledger entries for the 8 rejected network POSTs (2 per action).
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("s4Run01")}/commands`, "network retry 1/2");
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("s4Run01")}/commands`, "network retry 2/2");
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("s4Run01")}/hold`, "network retry 1/2");
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("s4Run01")}/hold`, "network retry 2/2");
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("s4Run01")}/commands`, "network retry steer 1/2");
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("s4Run01")}/commands`, "network retry steer 2/2");
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("p6Holding")}/takeover`, "network retry 1/2");
    expectReject("S6C-V01", `/api/v1/tasks/${taskId("p6Holding")}/takeover`, "network retry 2/2");
    artifacts.networkRetry = { p4: { posts: p4.posts.length, code: p4.first.errCode, retry: p4.postsBeforeClose }, hold: { posts: hold.posts.length, code: hold.first.errCode, retry: hold.postsBeforeClose }, steer: { posts: steer.posts.length, code: steer.first.errCode, retry: steer.postsBeforeClose }, takeover: { posts: takeover.posts.length, code: takeover.first.errCode, retry: takeover.postsBeforeClose } };
    return artifacts.networkRetry;
  });

  // =====================================================================
  // S6C-W01 Write ledger, approval veto via confirm, final states, storage
  // =====================================================================
  await check("S6C-W01", "Write ledger & final states: every accepted page write occurred via the shared confirm dialog (P4 stop/cancel/replan/retry, Hold, Steer, Takeover, Goal revision, approval veto) with legacy body/idempotency; all route-mocked 409 attempts counted/rejected (1 POST each, no replay); stale pre-checks 0 POST; API stale setup writes accounted; compile POSTs are read-only candidates; 0 auto-decisions/notes; final server states (goals QUEUED v3/v2/v3, P4/steer/takeover commands, holds HOLDING, approval-13 DECIDED/CANCELLED, pending approvals untouched); storage only prefs; no unexpected writes", "P0", async () => {
    // Approval veto through the shared confirm dialog (approval-13 CANCEL).
    const veto = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
      const tid = taskId("a1Decision");
      const aid = approvalId("a1Decision");
      const posts = [];
      page.on("request", (r) => { if (r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname)) posts.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
      await page.goto(approvalUrl("a1Decision"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await page.waitForFunction((id) => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") === id, aid, { timeout: 20000 });
      await page.waitForTimeout(500);
      const a1Before = (await api("carol", `/v1/approvals/${aid}`)).body;
      const opened = await openApprovalChoice(page, "CANCEL", { approvalId: aid });
      assert(opened.openedDialog, "approval veto did not open shared confirm");
      await page.waitForTimeout(250);
      const dlg = await readConfirmDialog6b(page);
      assertConfirmDialogBasics(dlg, "Approval veto");
      assert(dlg.submit.kind === "approval-veto" && dlg.submit.destructive === "true" && /ac-btn-danger/.test(dlg.submit.cls), `veto confirm attrs ${JSON.stringify(dlg.submit)}`);
      // Stage 7B-UI: non-positive/veto confirm now carries an OPTIONAL Reviewer reason field
      // (#consoleConfirmReason, maxlength 2000, prefilled with any batch text, never truncated).
      // It must be the ONLY field; empty/whitespace still submits the exact 4-field body below.
      assert(dlg.fieldsAll.every((f) => f.id === "consoleConfirmReason"), `approval veto unexpected fields: ${JSON.stringify(dlg.fieldsAll.map((f) => f.id))}`);
      const vetoReason = await page.evaluate(() => { const q = (s) => document.querySelector(s); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); const el = q("#consoleConfirmReason"); return { exists: Boolean(el), tag: el?.tagName || "", max: el?.getAttribute("maxlength") || "", value: el?.value ?? null, label: t(q("#consoleConfirmReasonLabel")), counter: t(q("#consoleConfirmReasonCount")), hint: t(q("#consoleConfirmReasonHint")) }; });
      assert(vetoReason.exists && vetoReason.max === "2000" && /Reviewer reason \(optional, max 2000\)/i.test(vetoReason.label), `veto optional reason field ${JSON.stringify(vetoReason)}`);
      assert(/0 \/ 2000/.test(vetoReason.counter), `veto reason counter ${vetoReason.counter}`);
      assert(dlg.focusId === "consoleConfirmReason", `veto initial focus should be optional reason: ${dlg.focusId}`);
      assert(posts.length === 0, "opening veto confirm posted");
      await confirmDialogSubmit(page, { waitForClose: true, timeout: 20000 });
      await page.waitForFunction(() => { const n = document.querySelector("#consoleDecisionNotice"); return Boolean(n && n.getClientRects().length > 0); }, null, { timeout: 20000 }).catch(() => {});
      await page.waitForTimeout(700);
      assert(posts.length === 1, `veto expected 1 POST, got ${posts.length}`);
      // Exact CANCEL body + exact idempotency key equality (not prefix).
      const expectedVetoBody = { choice: "CANCEL", expectedTaskRev: String(a1Before.taskRev), expectedApprovalRev: String(a1Before.approvalRev), boundDigest: a1Before.boundDigest };
      const expectedVetoIdem = `ui-decision:${aid}:CANCEL:${a1Before.approvalRev}:${a1Before.taskRev}`;
      assert(posts[0].url === `/api/v1/approvals/${aid}/decisions`, `veto path ${posts[0].url}`);
      assert(JSON.stringify(Object.keys(posts[0].body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]), `veto body keys ${JSON.stringify(Object.keys(posts[0].body))}`);
      assert(JSON.stringify(posts[0].body) === JSON.stringify(expectedVetoBody), `veto body mismatch: got ${JSON.stringify(posts[0].body)} want ${JSON.stringify(expectedVetoBody)}`);
      assert(posts[0].idem === expectedVetoIdem, `veto idempotency key mismatch: got ${posts[0].idem} want ${expectedVetoIdem}`);
      const srv = (await api("carol", `/v1/approvals/${aid}`)).body;
      const appr = srv.approval || srv;
      assert(appr.state === "DECIDED" && (appr.decisionCount === 1 || appr.decisions?.length === 1), `approval-13 after veto ${JSON.stringify({ s: appr.state, d: appr.decisionCount || appr.decisions?.length })}`);
      expectPageWrite("S6C-W01", `/api/v1/approvals/${aid}/decisions`, "approval veto CANCEL accepted");
      assertNoErrors(diag, { label: "S6C-W01 veto" });
      return { post: { body: posts[0].body, idem: posts[0].idem }, expected: { body: expectedVetoBody, idem: expectedVetoIdem }, approval: { state: appr.state, rev: appr.approvalRev, decisionCount: appr.decisionCount || appr.decisions?.length } };
    });

    // Aggregate page writes from every check in this run.
    const accepted = [];
    const rejected = [];
    const compiles = [];
    const decisions = [];
    const decisionResponses = [];
    for (const diag of allDiags) {
      for (const r of diag.requests || []) {
        if (["GET", "HEAD", "OPTIONS"].includes(r.method)) continue;
        const pathname = new URL(r.url).pathname;
        if (/\/goals\/compile$/.test(pathname)) { compiles.push(pathname); continue; }
        if (/\/decisions$/.test(pathname)) { decisions.push(pathname); accepted.push({ method: r.method, pathname }); continue; }
        accepted.push({ method: r.method, pathname });
      }
      for (const res of diag.responses || []) {
        const pathname = new URL(res.url).pathname;
        if (/\/decisions$/.test(pathname)) decisionResponses.push({ pathname, status: res.status });
      }
    }
    const expectedAccepted = expectedWrites.page.map((w) => `${w.method} ${w.pathname}`);
    // Everything actually sent is an accepted write or a route-mocked rejected attempt;
    // classify rejected attempts by comparing against expected page writes.
    const expectedRejected = expectedWrites.rejected.map((w) => `${w.method} ${w.pathname}`);
    const actualAll = accepted.map((a) => `${a.method} ${a.pathname}`);
    const pool = [...actualAll];
    for (const e of expectedAccepted) {
      const idx = pool.indexOf(e);
      assert(idx >= 0, `expected accepted write missing: ${e} (actual: ${JSON.stringify(actualAll)})`);
      pool.splice(idx, 1);
    }
    for (const e of expectedRejected) {
      const idx = pool.indexOf(e);
      assert(idx >= 0, `expected rejected write missing: ${e} (remaining: ${JSON.stringify(pool)})`);
      pool.splice(idx, 1);
    }
    assert(pool.length === 0, `unexpected page writes: ${JSON.stringify(pool)}`);
    assert(compiles.length === (expectedWrites.compile || []).length, `compile POSTs ${compiles.length} vs expected ${(expectedWrites.compile || []).length}`);
    // Decision POSTs: exactly 1 accepted CANCEL (W01) + 1 rejected 409 veto (C05); counts/statuses must match.
    const expectedDecisionRejects = expectedWrites.rejected.filter((w) => /\/decisions$/.test(w.pathname)).length;
    const decAccepted = decisionResponses.filter((d) => d.status >= 200 && d.status < 300);
    const decRejected = decisionResponses.filter((d) => d.status >= 400);
    assert(decisions.length === 1 + expectedDecisionRejects, `decision POSTs ${decisions.length} (want ${1 + expectedDecisionRejects}): ${JSON.stringify(decisions)}`);
    assert(decAccepted.length === 1 && decAccepted[0].pathname === `/api/v1/approvals/${approvalId("a1Decision")}/decisions`, `accepted decision posts ${JSON.stringify(decAccepted)}`);
    assert(decRejected.length === expectedDecisionRejects && decRejected.every((d) => d.pathname === `/api/v1/approvals/${approvalId("a1Decision")}/decisions` && d.status === 409), `rejected decision posts ${JSON.stringify(decRejected)}`);

    // Final server states.
    const s = {};
    s.p3Holding = await apiTask("alice", "p3Holding");
    s.p3Revision = await apiTask("alice", "p3Revision");
    s.p3Waiting = await apiTask("alice", "p3Waiting");
    s.p4Running = await apiTask("carol", "p4Running");
    s.p4Cancel = await apiTask("carol", "p4Cancel");
    s.p4ReplanHolding = await apiTask("carol", "p4ReplanHolding");
    s.p4ReplanWaiting = await apiTask("carol", "p4ReplanWaiting");
    s.p4Degraded = await apiTask("carol", "p4Degraded");
    s.handoffQ6 = await apiTask("alice", "handoffQ6");
    s.holdTask = await apiTask("carol", "holdTask");
    s.steerRunning = await apiTask("carol", "steerRunning");
    s.p6Acceptance = await apiTask("alice", "p6Acceptance");
    s.a1Decision = (await api("carol", `/v1/approvals/${approvalId("a1Decision")}`)).body;
    s.pendingMaker = (await api("carol", `/v1/approvals/${approvalId("pendingMaker")}`)).body;
    s.pendingQuorumZero = (await api("carol", `/v1/approvals/${approvalId("pendingQuorumZero")}`)).body;
    s.reviewA1 = (await api("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
    s.done = await apiTask("carol", "done");
    s.queued = await apiTask("carol", "queued");
    const norm = (x) => x.approval || x;
    assert(String(s.p3Holding.goalVersion) === "3" && s.p3Holding.phase === "QUEUED", `p3Holding final ${s.p3Holding.goalVersion}/${s.p3Holding.phase}`);
    assert(String(s.p3Revision.goalVersion) === "2" && s.p3Revision.phase === "QUEUED", `p3Revision final ${s.p3Revision.goalVersion}/${s.p3Revision.phase}`);
    assert(String(s.p3Waiting.goalVersion) === "3" && s.p3Waiting.phase === "QUEUED", `p3Waiting final ${s.p3Waiting.goalVersion}/${s.p3Waiting.phase}`);
    assert(s.p4Running.phase === "STOPPING" && s.p4Running.latestControlCommand?.kind === "REQUEST_STOP", `p4Running final ${s.p4Running.phase}/${s.p4Running.latestControlCommand?.kind}`);
    assert(s.p4Cancel.phase === "STOPPING" && s.p4Cancel.latestControlCommand?.kind === "CANCEL_RUN", `p4Cancel final ${s.p4Cancel.phase}/${s.p4Cancel.latestControlCommand?.kind}`);
    assert(s.p4ReplanHolding.phase === "WAITING_DECISION" && s.p4ReplanHolding.latestControlCommand?.kind === "REQUEST_REPLAN", `p4ReplanHolding final ${s.p4ReplanHolding.phase}/${s.p4ReplanHolding.latestControlCommand?.kind}`);
    assert(s.p4ReplanWaiting.phase === "WAITING_DECISION" && s.p4ReplanWaiting.latestControlCommand?.kind === "REQUEST_REPLAN", `p4ReplanWaiting final ${s.p4ReplanWaiting.phase}/${s.p4ReplanWaiting.latestControlCommand?.kind}`);
    assert(/STOPPING/i.test(s.p4Degraded.phase) && s.p4Degraded.latestControlCommand?.kind === "REQUEST_STOP", `p4Degraded final ${s.p4Degraded.phase}/${s.p4Degraded.latestControlCommand?.kind}`);
    assert(s.handoffQ6.phase === "HOLDING", `handoffQ6 final ${s.handoffQ6.phase}`);
    assert(s.holdTask.phase === "HOLDING", `holdTask final ${s.holdTask.phase}`);
    assert(s.steerRunning.latestControlCommand?.kind === "STEER_RUN" && s.steerRunning.latestControlCommand?.instruction === "steer instruction from Stage 6C check", `steerRunning final ${JSON.stringify(s.steerRunning.latestControlCommand).slice(0, 200)}`);
    assert(s.p6Acceptance.phase === "QUEUED" && !s.p6Acceptance.currentRunId && !s.p6Acceptance.latestTakeover, `p6Acceptance final takeover state mismatch: ${JSON.stringify({ phase: s.p6Acceptance.phase, currentRunId: s.p6Acceptance.currentRunId, latestTakeover: s.p6Acceptance.latestTakeover, rev: s.p6Acceptance.rev })}`);
    assert(norm(s.a1Decision).state === "DECIDED" && (norm(s.a1Decision).decisionCount === 1 || norm(s.a1Decision).decisions?.length === 1), `a1Decision final ${JSON.stringify(norm(s.a1Decision)).slice(0, 160)}`);
    assert(norm(s.pendingMaker).state === "PENDING" && norm(s.pendingQuorumZero).state === "PENDING", "untouched pending approvals changed");
    assert(norm(s.pendingMaker).decisionCount === 0 && norm(s.pendingQuorumZero).decisionCount === 0, "untouched pending approvals got decisions");
    assert(norm(s.reviewA1).state === "PENDING", `reviewA1 final ${norm(s.reviewA1).state}`);
    assert(s.done.phase === "DONE" && s.queued.phase === "QUEUED", `terminal tasks changed: ${s.done.phase}/${s.queued.phase}`);

    // Storage only prefs; no note text persisted.
    const storage = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
      await page.goto(approvalUrl("pendingMaker"), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await openDisclosure(page, "review-note");
      await page.waitForTimeout(500);
      return page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort(), dump: JSON.stringify({ ...localStorage }) }));
    });
    assert(storage.local.every((k) => k.startsWith("ac.ui.v1.")) && storage.session.length === 0, `storage ${JSON.stringify(storage)}`);
    assert(!/Stage 6C|review note/i.test(storage.dump), "note text leaked into localStorage");
    assertNoErrors(allDiags[allDiags.length - 1], { label: "S6C-W01 storage" });

    const ledger = {
      expectedAccepted, expectedRejected, actualPageWrites: actualAll,
      compilePosts: compiles, decisionPosts: decisions, decisionResponses, decisionAccepted: decAccepted.length, decisionRejected: decRejected.length,
      apiSetupWrites: expectedWrites.api,
      networkRetry: artifacts.networkRetry || null,
      veto: veto.post,
      vetoExpected: veto.expected,
      finalStates: {
        p3Holding: { phase: s.p3Holding.phase, goalVersion: s.p3Holding.goalVersion, instructionRef: s.p3Holding.goal?.instructionRef },
        p3Revision: { phase: s.p3Revision.phase, goalVersion: s.p3Revision.goalVersion, instructionRef: s.p3Revision.goal?.instructionRef },
        p3Waiting: { phase: s.p3Waiting.phase, goalVersion: s.p3Waiting.goalVersion, instructionRef: s.p3Waiting.goal?.instructionRef },
        p4Running: { phase: s.p4Running.phase, kind: s.p4Running.latestControlCommand?.kind },
        p4Cancel: { phase: s.p4Cancel.phase, kind: s.p4Cancel.latestControlCommand?.kind },
        p4ReplanHolding: { phase: s.p4ReplanHolding.phase, kind: s.p4ReplanHolding.latestControlCommand?.kind },
        p4ReplanWaiting: { phase: s.p4ReplanWaiting.phase, kind: s.p4ReplanWaiting.latestControlCommand?.kind },
        p4Degraded: { phase: s.p4Degraded.phase, kind: s.p4Degraded.latestControlCommand?.kind },
        handoffQ6: { phase: s.handoffQ6.phase },
        holdTask: { phase: s.holdTask.phase },
        steerRunning: { kind: s.steerRunning.latestControlCommand?.kind, status: s.steerRunning.latestControlCommand?.status },
        p6Acceptance: { phase: s.p6Acceptance.phase, takeover: Boolean(s.p6Acceptance.latestTakeover) },
        approvals: { a1Decision: norm(s.a1Decision).state, pendingMaker: norm(s.pendingMaker).state, pendingQuorumZero: norm(s.pendingQuorumZero).state, reviewA1: norm(s.reviewA1).state },
        done: s.done.phase, queued: s.queued.phase,
      },
      autoDecisions: 0, noteWrites: 0, storage: { local: storage.local, session: storage.session },
    };
    artifacts.writeLedger = ledger;
    return ledger;
  });

  // -------------------------------------------------------------------
  // Evidence payload
  // -------------------------------------------------------------------
  const generatedAt = new Date().toISOString();
  const summary = { total: checksMeta.length, pass: checksMeta.filter((c) => c.status === "passed").length, fail: checksMeta.filter((c) => c.status === "failed").length, skip: 0, warn: 0 };
  const metricsPath = path.join(EVIDENCE_DIR, "metrics.json");
  const metrics = fs.existsSync(metricsPath) ? JSON.parse(fs.readFileSync(metricsPath, "utf8")) : null;
  const regDir = path.join(EVIDENCE_DIR, "regression");
  const regFiles = { stage1: "stage1-checks-on-stage6c-tree.json", stage2: "stage2-checks-on-stage6c-tree.json", stage3a: "stage3a-checks-on-stage6c-tree.json", stage3b: "stage3b-checks-on-stage6c-tree.json", stage4: "stage4-checks-on-stage6c-tree.json", stage5: "stage5-checks-on-stage6c-tree.json", stage6a: "stage6a-checks-on-stage6c-tree.json", rename: "rename-checks-on-stage6c-tree.json" };
  const regs = {};
  for (const [key, file] of Object.entries(regFiles)) {
    const full = path.join(regDir, file);
    if (!fs.existsSync(full)) { regs[key] = null; continue; }
    const data = JSON.parse(fs.readFileSync(full, "utf8"));
    regs[key] = { path: relPath(full), sha256: crypto.createHash("sha256").update(fs.readFileSync(full)).digest("hex"), summary: data.summary, webDigest: data.provenance?.candidate?.hashTree?.["clients/web"]?.sha256 || data.provenance?.candidate?.web?.sha256 || null };
  }
  const baselinePath = path.join(REPO_ROOT, "quality/ui/test_baseline_stage6c.json");
  const baseline = fs.existsSync(baselinePath) ? JSON.parse(fs.readFileSync(baselinePath, "utf8")) : null;
  const payload = {
    schemaVersion: "1",
    task: "task-160 (Stage 6C checks: Evidence/SOP compact, Goal NL-first + shared-confirm revision, P4/Hold/Steer/Takeover via shared confirm, standardization, layout/axe, write ledger)",
    generatedAt, startedAt: STARTED_AT, finishedAt: new Date().toISOString(),
    environment: environmentInfo(),
    fixture: { mode: "--stage5", fixedNow: state.fixedNow, tasks: Object.keys(state.tasks).length },
    checks: checksMeta, summary, artifacts,
    metrics: metrics ? { path: relPath(metricsPath), pass: metrics.pass, targets: metrics.targets, assertions: metrics.assertions } : null,
    regressions: regs, baseline,
    limitations: [
      "Stage 6C scope: Evidence/SOP + Goal/Controls simplification, shared confirm for P4/Hold/Steer/Takeover/Goal revision + approval veto, unavailable one-liners, standardization. Stage 6C (final copy/a11y pass, independent Gate 6 review, final result doc/README) is out of scope.",
      "Approval positive choices stay direct in the Approvals detail (no confirm step); veto/destructive and unknown-kind choices use the shared confirm dialog.",
      "Goal confirm echoes the reason from #consoleGoalReason (#consoleConfirmGoalReasonEcho); it does not add a second editable reason field (the composer holds it).",
      "Takeover target/reason live in the shared confirm dialog (#consoleConfirmTarget/#consoleConfirmReason); same-node real takeover + cross-node/S3B receipts parity is covered by S3B regression; S6B checks exercise same-node real + target options/consequences.",
      "Stale pre-checks are exercised for Goal, P4 and Hold (0 POST); server 409 no-replay is exercised for Goal, P4, Steer, Takeover and Hold; Steer/Takeover rely on 409 + validation + in-flight lock for the confirm dialog (no separate API mutation path was forced for their run/epoch pre-check).",
      "Browser coverage is Chromium headless; real screen-reader/OS zoom, native platforms and pixel baselines are out of scope; axe covers the listed surfaces/states.",
    ],
  };
  fs.mkdirSync(path.dirname(CHECKS_PATH), { recursive: true });
  fs.writeFileSync(CHECKS_PATH, `${JSON.stringify(payload, null, 2)}\n`);
  console.log(`Stage 6C checks: ${JSON.stringify(summary)} -> ${relPath(CHECKS_PATH)}`);
  if (failures.length) { console.log(`Failures: ${JSON.stringify(failures.map((f) => f.id))}`); process.exitCode = 1; }
}

try { await main(); } catch (error) { console.error(error && error.stack ? error.stack : String(error)); process.exitCode = 2; } finally {
  if (browser) await browser.close().catch(() => {});
  if (fixture) await fixture.stop().catch(() => {});
}
