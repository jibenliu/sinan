#!/usr/bin/env node
/*
 * Stage 5A browser checks (task-150): text-first review note in approval
 * detail + Stage 4 P2 fixes (queue unavailable indicator, modifier-gated
 * shortcuts, Escape with pending g, blocked preflight no-decision) + a11y,
 * layout, write ledger, and decision body/idempotency parity.
 *
 * Uses quality/ui/run_fixture.py --stage5 (234 real-API tasks: Stage 4 233 +
 * reviewA1 pending A1 CORRECTION with real preview diff).
 * Writes .artifacts/ui/stage5/checks.json (or --out <path>); refuses to
 * overwrite accepted stage5/checks.json unless --allow-accepted-overwrite.
 *
 * Usage: node quality/ui/run_stage5_checks.mjs [--no-layout] [--no-axe]
 *        [--only=...] [--out <path>]
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";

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
import { isStage6a, openWorkbenchTab, openDisclosure, openProfileMenu } from "./lib/stage6a_nav.mjs";
import {
  STAGE5_CAPTURE_CONFIGS,
  STAGE5_SCREENS,
  gotoStage5Screen,
  prepareStage5Screen,
  stage5ScreenUrl,
} from "./lib/stage5_screens.mjs";
import { stage5Provenance, stage5EvidenceDocs } from "./lib/stage5_provenance.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage5");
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
  throw new Error(`refusing to overwrite accepted Stage 5 checks ${relPath(CHECKS_PATH_DEFAULT)}; pass --out <path> or --allow-accepted-overwrite`);
}
const ONLY = (process.argv.find((arg) => arg.startsWith("--only=")) || "").slice(7).split(",").filter(Boolean);
const NO_LAYOUT = process.argv.includes("--no-layout");
const NO_AXE = process.argv.includes("--no-axe");
const STARTED_AT = new Date().toISOString();

let fixture = null;
let state = null;
let browser = null;
const checksMeta = [];
const artifacts = {};
const allDiags = [];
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

const taskId = (key) => state.tasks[key].taskId;
const approvalId = (key) => state.tasks[key].approvalId;
function approvalUrl(key, { lang = "en", theme = "light" } = {}) {
  return urlFor(state, { project: "P9", task: taskId(key), approval: approvalId(key), lang, theme });
}
function tasksUrl({ lang = "en", theme = "light" } = {}) {
  return urlFor(state, { project: "P9", view: "tasks", lang, theme });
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
  return { status: response.status, body: parsed };
}
function writesOf(diag) {
  return diag.requests.filter((r) => r.method !== "GET" && r.method !== "HEAD" && r.method !== "OPTIONS");
}
function decisionsOf(diag) {
  return diag.requests.filter((r) => r.method === "POST" && /\/decisions$/.test(new URL(r.url).pathname));
}

// ---------------------------------------------------------------------------
// DOM readers
// ---------------------------------------------------------------------------
async function openApproval(page, key, { lang = "en", theme = "light", steerRunning = false } = {}) {
  if (steerRunning) {
    await page.route(`**/api/v1/tasks/${taskId(key)}`, async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      body.phase = "RUNNING";
      if (!body.currentRunId) body.currentRunId = state.tasks[key].runId || "run-1";
      if (body.currentRunEpoch === undefined || body.currentRunEpoch === null) body.currentRunEpoch = state.tasks[key].epoch ?? "1";
      body.latestControlCommand = null;
      await route.fulfill({ response, body: JSON.stringify(body) });
    });
  }
  await page.goto(approvalUrl(key, { lang, theme }), { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail") && document.querySelector("#consoleApprovalPreflight")), null, { timeout: 25000 });
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewNote")), null, { timeout: 15000 });
  await page.waitForTimeout(350);
  // Stage 6A: Approvals tab + collapsed preview/review-note disclosures. Stage 5A
  // R01-R07 exercise the expanded review-note/preview composition, so open them
  // here (equivalent to the Stage 5A baseline state); Stage 6A checks separately
  // verify the collapsed defaults.
  if (await isStage6a(page)) {
    await openWorkbenchTab(page, "approvals");
    await openDisclosure(page, "preview").catch(() => {});
    await openDisclosure(page, "review-note");
  }
}

async function ensureReviewOpen(page) {
  if (!(await isStage6a(page))) return;
  await openWorkbenchTab(page, "approvals");
  await openDisclosure(page, "preview").catch(() => {});
  await openDisclosure(page, "review-note");
}

async function readReview(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => {
      if (!el) return false;
      const panel = el.closest("[data-tab-panel]");
      const tabHidden = Boolean(panel && panel.hidden);
      const hiddenAnc = el.closest("[hidden]");
      if (hiddenAnc && (!panel || hiddenAnc !== panel)) return false;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden") return false;
      if (tabHidden) return true;
      return el.getBoundingClientRect().height > 0;
    };
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const section = q("#consoleReviewNote");
    const input = q("#consoleReviewNoteInput");
    const err = q("#consoleReviewNoteError");
    const status = q("#consoleReviewNoteStatus");
    const active = document.activeElement;
    return {
      exists: Boolean(section),
      visible: vis(section),
      approvalId: attr(section, "data-approval-id"),
      taskId: attr(section, "data-task-id"),
      goalAvailable: attr(section, "data-goal-available"),
      steerAvailable: attr(section, "data-steer-available"),
      composedLength: Number(attr(section, "data-composed-length") || 0),
      title: (q("#consoleReviewNoteTitle")?.textContent || "").trim(),
      honest: (q("#consoleReviewNoteHonest")?.textContent || "").trim(),
      input: { exists: Boolean(input), value: input?.value ?? "", maxlength: attr(input, "maxlength"), rows: attr(input, "rows"), describedBy: attr(input, "aria-describedby"), focusKey: attr(input, "data-focus-key") },
      count: (q("#consoleReviewNoteCount")?.textContent || "").trim(),
      error: { visible: vis(err), text: (err?.textContent || "").trim(), code: attr(err, "data-code"), role: attr(err, "role"), hidden: err?.hidden ?? null },
      status: { visible: vis(status), text: (status?.textContent || "").trim(), copyState: attr(status, "data-copy-state"), role: attr(status, "role"), ariaLive: attr(status, "aria-live") },
      files: qa("#consoleReviewNoteFiles button[data-review-file]").map((el) => ({ path: attr(el, "data-path"), file: attr(el, "data-review-file"), action: attr(el, "data-review-action"), text: (el.textContent || "").trim(), title: attr(el, "title"), focusKey: attr(el, "data-focus-key"), rect: (() => { const b = el.getBoundingClientRect(); return { w: Math.round(b.width), h: Math.round(b.height) }; })() })),
      noFiles: vis(q("#consoleReviewNoteNoFiles")),
      select: { exists: Boolean(q("#consoleReviewNoteFileSelect")), value: q("#consoleReviewNoteFileSelect")?.value ?? "", options: qa("#consoleReviewNoteFileSelect option").map((o) => o.value) },
      line: { exists: Boolean(q("#consoleReviewNoteLine")), value: q("#consoleReviewNoteLine")?.value ?? "", maxlength: attr(q("#consoleReviewNoteLine"), "maxlength"), inputmode: attr(q("#consoleReviewNoteLine"), "inputmode") },
      addRef: { exists: Boolean(q("#consoleReviewNoteAddRef")), text: (q("#consoleReviewNoteAddRef")?.textContent || "").trim(), disabled: q("#consoleReviewNoteAddRef")?.disabled ?? null },
      refs: qa("#consoleReviewNoteRefs [data-review-ref]").map((el) => ({ ref: attr(el, "data-ref"), text: (el.textContent || "").trim(), removeAction: attr(el.querySelector("button[data-ref]"), "data-review-action"), removeHasAttr: Boolean(el.querySelector("[data-review-ref-remove]")) })),
      refsEmpty: vis(q("#consoleReviewNoteRefsEmpty")),
      refsLabel: attr(q("#consoleReviewNoteRefs"), "aria-label"),
      copy: { exists: Boolean(q("#consoleReviewNoteCopy")), text: (q("#consoleReviewNoteCopy")?.textContent || "").trim(), available: attr(q("#consoleReviewNoteCopy"), "data-available"), hasContent: attr(q("#consoleReviewNoteCopy"), "data-has-content"), disabled: q("#consoleReviewNoteCopy")?.disabled ?? null },
      useGoal: { exists: Boolean(q("#consoleReviewNoteUseGoal")), text: (q("#consoleReviewNoteUseGoal")?.textContent || "").trim(), available: attr(q("#consoleReviewNoteUseGoal"), "data-available"), disabled: q("#consoleReviewNoteUseGoal")?.disabled ?? null, hint: (q("#consoleReviewNoteGoalHint")?.textContent || "").trim(), hintAvail: attr(q("#consoleReviewNoteGoalHint"), "data-available") },
      useSteer: { exists: Boolean(q("#consoleReviewNoteUseSteer")), text: (q("#consoleReviewNoteUseSteer")?.textContent || "").trim(), available: attr(q("#consoleReviewNoteUseSteer"), "data-available"), denial: attr(q("#consoleReviewNoteUseSteer"), "data-denial"), disabled: q("#consoleReviewNoteUseSteer")?.disabled ?? null, hint: (q("#consoleReviewNoteSteerHint")?.textContent || "").trim(), hintAvail: attr(q("#consoleReviewNoteSteerHint"), "data-available") },
      activeId: active?.id || "",
      activeInReview: Boolean(active && section && section.contains(active)),
      goalReason: q("#consoleGoalReason")?.value ?? null,
      goalSectionVisible: vis(q("#consoleGoalRevision")),
      steerSectionVisible: vis(q("#consoleSteer")),
      steerInput: q("#consoleSteerInput")?.value ?? null,
      steerCount: (q("#consoleSteerCharCount")?.textContent || "").trim(),
      sectionAfterPreview: Boolean(section && q("#consoleApprovalPreview") && (q("#consoleApprovalPreview").compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING)),
      sectionAfterActions: Boolean(section && q("#consoleApprovalActions") && (q("#consoleApprovalActions").compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING)),
      previewVisible: vis(q("#consoleApprovalPreview")),
      reviewChangesAfterNote: Boolean(section && q("#consoleReviewChanges") && (section.compareDocumentPosition(q("#consoleReviewChanges")) & Node.DOCUMENT_POSITION_FOLLOWING)),
      bodyHasNote: (document.body.innerText || "").includes("References"),
    };
  });
}

async function readGeneral(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => {
      if (!el) return false;
      const panel = el.closest("[data-tab-panel]");
      const tabHidden = Boolean(panel && panel.hidden);
      const hiddenAnc = el.closest("[hidden]");
      if (hiddenAnc && (!panel || hiddenAnc !== panel)) return false;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden") return false;
      if (tabHidden) return true;
      return el.getBoundingClientRect().height > 0;
    };
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const ind = q("#consolePendingIndicator");
    const pre = q("#consoleApprovalPreflight");
    const tn = q("#consoleTopbarNeeds");
    const tnCount = q("#consoleNeedsCount");
    const needsSection = q('[data-section="needs"]');
    return {
      url: location.href,
      path: location.pathname,
      search: location.search,
      activeId: document.activeElement?.id || "",
      indicator: ind ? { text: (ind.textContent || "").trim(), unavailable: attr(ind, "data-unavailable"), count: attr(ind, "data-count"), ariaLabel: attr(ind, "aria-label"), visible: vis(ind), rect: (() => { const b = ind.getBoundingClientRect(); return { w: Math.round(b.width), h: Math.round(b.height) }; })() } : null,
      topbarNeeds: tn ? { text: (tn.textContent || "").replace(/\s+/g, " ").trim(), ariaLabel: attr(tn, "aria-label"), count: (tnCount?.textContent || "").trim(), countAttr: attr(tn, "data-count"), visible: vis(tn) } : null,
      needsSectionState: attr(needsSection, "data-needs-state"),
      needsError: { visible: vis(q("#consoleNeedsSectionError")), text: (q("#consoleNeedsSectionError")?.textContent || "").replace(/\s+/g, " ").trim(), role: attr(q("#consoleNeedsSectionError"), "role"), code: attr(q("#consoleNeedsSectionError"), "data-code") },
      needsRetry: vis(q("#consoleNeedsSectionRetry")),
      needsListRows: qa("#consoleNeedsList [data-needs-row]").length,
      needsOpenDock: Boolean(q("#consoleOpenNeedsDock") && vis(q("#consoleOpenNeedsDock"))),
      preflight: pre ? { decidable: attr(pre, "data-decidable"), state: attr(pre, "data-preflight-state"), positiveChoice: attr(pre, "data-positive-choice"), eligibility: attr(pre, "data-eligibility"), boundDigest: attr(pre, "data-bound-digest"), items: qa("#consoleApprovalPreflight [data-preflight-item]").map((el) => ({ id: attr(el, "data-preflight-item"), text: (el.textContent || "").trim() })), noDecision: (q('[data-preflight-item="no-decision"]')?.textContent || "").trim(), positive: (q('[data-preflight-item="positive"]')?.textContent || "").trim(), veto: (q('[data-preflight-item="veto"]')?.textContent || "").trim() } : null,
      paletteOpen: Boolean(q("#consolePalette") && !q("#consolePalette").hidden && vis(q("#consolePalettePanel"))),
      helpOpen: Boolean(q("#consoleShortcutsDialog") && !q("#consoleShortcutsDialog").hidden && vis(q("#consoleShortcutsPanel"))),
      dockOpen: Boolean(q("#consoleNeedsDock") && !q("#consoleNeedsDock").hidden),
      dockError: vis(q("#consoleNeedsDockError")),
      dockRetry: vis(q("#consoleNeedsDockRetry")),
      workspaceVisible: vis(q("#consoleApprovalDetail")) || vis(q("#consoleWorkbenchOverview")),
      taskSelect: q("#consoleTaskSelect")?.value ?? null,
      navCurrent: qa("[data-wb-section-nav][aria-current='true']").map((el) => attr(el, "data-section-target")),
      hintG: vis(q("#consoleShortcutHint")),
      storage: { local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort() },
      texts: { body: (document.body.innerText || "").slice(0, 400) },
    };
  });
}

async function fillNote(page, text) {
  await ensureReviewOpen(page);
  const input = page.locator("#consoleReviewNoteInput");
  await input.waitFor({ state: "visible", timeout: 12000 });
  await input.fill(text);
  await page.waitForTimeout(200);
}
async function addFileRef(page, p) {
  await page.locator(`#consoleReviewNoteFiles button[data-review-file][data-path="${p}"]`).first().click();
  await page.waitForTimeout(160);
}
async function addLineRef(page, p, line) {
  await page.locator("#consoleReviewNoteFileSelect").selectOption(p);
  await page.locator("#consoleReviewNoteLine").fill(String(line));
  await page.locator("#consoleReviewNoteAddRef").click();
  await page.waitForTimeout(200);
}
async function removeRef(page, ref) {
  await page.locator(`#consoleReviewNoteRefs button[data-ref="${ref}"]`).first().click();
  await page.waitForTimeout(180);
}

const NOTE_SHORT = "Verify footer copy before accepting.";
const NOTE_LONG_GOAL = "Review: request CORRECT after verifying footer copy, styles and boot ordering in preview.";
const composed = (text, refs, heading = "References") => {
  const parts = [];
  if (text) parts.push(text);
  if (refs && refs.length) parts.push(`${heading}:\n${refs.map((r) => `- ${r}`).join("\n")}`);
  return parts.join("\n\n");
};

// ---------------------------------------------------------------------------
// Screens
// ---------------------------------------------------------------------------
const flattenNote = (text, refs, heading = "References") => {
  const composedText = composed(text, refs, heading);
  return composedText.replace(/:\s*\n-\s*/g, ": ").replace(/\n-\s*/g, "; ").replace(/\n+/g, " · ").trim();
};
// Stage 8 revised Stage 7B honest copy (exact current i18n wording).
const EXPECTED_LONG = "The note and any unresolved session notes form the batch. Notes are kept in this browser session only and are not saved as annotations; the batch sent as a decision reason is stored with the decision (approval history/audit export) and delivered to the node as untrusted guidance. It never changes permissions or approval authority. Structured annotations (Stage 5B) remain deferred.";
const EXPECTED_LONG_ZH = "备注与未解决的会话内备注组成批次。备注仅保存在本会话的浏览器内存中，不会存为结构化批注；作为决策原因发送的批次会随决定保存（审批历史/审计导出）并作为不可信指导投递给节点，不会改变权限或审批权威。结构化批注（阶段 5B）仍然延后。";

async function runChecks() {
  // S5-F01: fixture/API preconditions.
  await check(
    "S5-F01",
    "Stage 5A fixture/API: 234 tasks; reviewA1 = pending A1 CORRECTION N=2 0/2 WAITING_DECISION goal v2 with real 3-file preview diff; p6Acceptance FINAL AWAITING_ACCEPTANCE; decided/expired approvals; carol queue 16; no writes",
    "P0",
    async () => {
      assert(Object.keys(state.tasks).length === 234, `tasks ${Object.keys(state.tasks).length}`);
      const review = state.tasks.reviewA1;
      assert(review.phase === "WAITING_DECISION" && review.approvalKind === "CORRECTION" && review.approvalState === "PENDING", JSON.stringify(review));
      const detail = (await apiFetch("carol", `/v1/tasks/${review.taskId}`)).body;
      assert(detail.phase === "WAITING_DECISION" && detail.goalVersion === "2" && detail.creator === "alice@example.com", JSON.stringify({ p: detail.phase, g: detail.goalVersion }));
      const approval = (await apiFetch("carol", `/v1/approvals/${review.approvalId}`)).body;
      assert(approval.kind === "CORRECTION" && approval.state === "PENDING" && approval.requiredApprovals === 2 && approval.decisionCount === 0 && approval.executable === true, JSON.stringify({ k: approval.kind, s: approval.state, r: approval.requiredApprovals }));
      const preview = approval.boundFacts?.preview;
      assert(preview && preview.files?.length === 3, `preview files ${preview?.files?.length}`);
      assert(JSON.stringify(preview.files.map((f) => f.path)) === JSON.stringify(["web/index.html", "web/styles.css", "src/app.js"]), JSON.stringify(preview.files.map((f) => f.path)));
      assert(preview.files.every((f) => typeof f.diff === "string" && f.diff.length > 10), "preview diffs missing");
      assert(String(preview.previewDigest || "").startsWith("sha256:"), "previewDigest missing");
      const p6 = (await apiFetch("carol", `/v1/approvals/${approvalId("p6Acceptance")}`)).body;
      assert(p6.kind === "FINAL" && p6.state === "PENDING" && p6.requiredApprovals === 1, JSON.stringify({ k: p6.kind, s: p6.state }));
      const p6t = (await apiFetch("carol", `/v1/tasks/${taskId("p6Acceptance")}`)).body;
      assert(p6t.phase === "AWAITING_ACCEPTANCE", p6t.phase);
      const sc = (await apiFetch("carol", `/v1/approvals/${approvalId("steerCorrecting")}`)).body;
      assert(sc.kind === "CORRECTION" && sc.state === "DECIDED", JSON.stringify({ k: sc.kind, s: sc.state }));
      const fe = (await apiFetch("carol", `/v1/approvals/${approvalId("finalExpired")}`)).body;
      assert(fe.state === "EXPIRED", fe.state);
      const p3w = (await apiFetch("carol", `/v1/tasks/${taskId("p3Waiting")}`)).body;
      assert(p3w.phase === "WAITING_DECISION", p3w.phase);
      const overview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      const queue = overview.queue.map((q) => q.approvalId);
      assert(queue.length === 16, `queue ${queue.length}`);
      assert(queue.includes(review.approvalId), "reviewA1 missing from queue");
      assert(!queue.includes(approvalId("s4SelfMaker")), "s4SelfMaker should not be in carol queue");
      assert(overview.approvals.pending === 20, `pending ${overview.approvals.pending}`);
      const before = (await apiFetch("carol", `/v1/approvals/${review.approvalId}`)).body.decisions?.length || 0;
      assert(before === 0, `reviewA1 decisions ${before}`);
      return { totalTasks: 234, queue: 16, pending: 20, reviewA1: { taskId: review.taskId, approvalId: review.approvalId, previewFiles: preview.files.map((f) => f.path), previewDigest: preview.previewDigest, requiredApprovals: approval.requiredApprovals, decisionCount: approval.decisionCount, goalVersion: detail.goalVersion } };
    }
  );

  // S5-R01: composer structure, copy, honest statement, zh/en, decided/expired.
  await check(
    "S5-R01",
    "Review note composer: directly under Stage 8 decision-card actions (Review changes/preview on demand after it); accurate A3-reason/no-persistence copy (old API-reason wording absent); textarea ≤500 + counter; 3 preview-file ref buttons + line controls; refs list; Copy/Use actions with honest hints; enabled/disabled by task eligibility; composer available for pending/decided/expired; zh/en; 0 writes",
    "P0",
    async () => {
      const en = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        const r = await readReview(page);
        assert(r.exists && r.visible, "review note not visible");
        assert(r.approvalId === approvalId("reviewA1") && r.taskId === taskId("reviewA1"), `ids ${r.approvalId}/${r.taskId}`);
        // Stage 8 default IA: the decision card/actions come first, the optional
        // review note follows directly, and Review changes/preview is the
        // on-demand region after it (Stage 5A had preview before the note).
        assert(r.sectionAfterActions, "review note is not after decision-card actions");
        assert(r.reviewChangesAfterNote && r.previewVisible, `Review changes/preview not available after note (afterNote=${r.reviewChangesAfterNote}, previewVisible=${r.previewVisible})`);
        assert(r.honest === EXPECTED_LONG, `honest copy: ${r.honest}`);
        assert(!/do not accept a reason\/annotations/i.test(r.honest), "old A3-reason copy must be absent");
        assert(r.input.maxlength === "500" && r.input.rows === "3", `input attrs ${r.input.maxlength}/${r.input.rows}`);
        assert(r.count === "0 / 500", `count ${r.count}`);
        assert(JSON.stringify(r.files.map((f) => f.path)) === JSON.stringify(["web/index.html", "web/styles.css", "src/app.js"]), `files ${JSON.stringify(r.files.map((f) => f.path))}`);
        assert(r.files.every((f) => f.action === "add-file" && f.file === f.path && f.text.startsWith("＋")), `file buttons ${JSON.stringify(r.files)}`);
        assert(r.select.options.length === 3 && r.select.value === "web/index.html", `select ${JSON.stringify(r.select)}`);
        assert(r.line.maxlength === "7" || r.line.maxlength === "6", `line maxlength ${r.line.maxlength}`);
        assert(r.line.inputmode === "numeric", `line inputmode ${r.line.inputmode}`);
        assert(r.addRef.exists && r.addRef.disabled === false, "add-ref missing/disabled");
        assert(r.refs.length === 0 && r.refsEmpty === true, `refs initial ${JSON.stringify(r.refs)}`);
        assert(r.refsLabel && r.refsLabel.length > 0, "refs label missing");
        assert(r.useGoal.text === "Use in goal revision reason" && r.useGoal.available === "true" && r.useGoal.disabled === true, `useGoal ${JSON.stringify(r.useGoal)}`);
        assert(r.useGoal.hint === "Add note text or references first.", `goal hint empty: ${r.useGoal.hint}`);
        assert(r.useSteer.text === "Use in steer instruction" && r.useSteer.available === "false" && r.useSteer.disabled === true && r.useSteer.denial, `useSteer ${JSON.stringify(r.useSteer)}`);
        assert(/Waiting for decision|WAITING_DECISION/.test(r.useSteer.hint) && /does not allow steer/.test(r.useSteer.hint), `steer hint ${r.useSteer.hint}`);
        assert(r.status.role === "status" && r.status.ariaLive === "polite", `status aria ${r.status.role}/${r.status.ariaLive}`);
        assert(r.error.role === "alert" && r.error.hidden === true, `error initial ${JSON.stringify(r.error)}`);
        assert(r.copy.exists && !r.copy.disabled, "copy missing/disabled");
        assertNoRuntimeErrors(diag, { label: "S5-R01" });
        assert(writesOf(diag).length === 0, `unexpected writes ${JSON.stringify(writesOf(diag))}`);
        return r;
      });
      // zh copy.
      await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "zh", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1", { lang: "zh" });
        const r = await readReview(page);
        // Stage 8 renamed the zh label to "记录备注" (en "Note for the record").
        assert(/记录备注/.test(r.title), `zh title ${r.title}`);
        assert(r.honest === EXPECTED_LONG_ZH, `zh honest ${r.honest}`);
        assert(!/不接受原因\/批注/.test(r.honest), "old zh A3-reason copy must be absent");
        assert(r.useGoal.text === "用于目标修订原因" && r.useSteer.text === "用于引导指令", `zh actions ${r.useGoal.text}/${r.useSteer.text}`);
        assert(r.copy.text === "复制备注", `zh copy ${r.copy.text}`);
        assert(/当前阶段/.test(r.useSteer.hint) && /引导/.test(r.useSteer.hint), `zh steer hint ${r.useSteer.hint}`);
        assertNoRuntimeErrors(diag, { label: "S5-R01-zh" });
        assert(writesOf(diag).length === 0, "zh writes");
      });
      // p6Acceptance: AWAITING_ACCEPTANCE -> P3 + steer unavailable with hints.
      const p6 = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "p6Acceptance");
        await fillNote(page, "Note only.");
        const r = await readReview(page);
        assert(r.goalAvailable === "false" && r.useGoal.available === "false" && r.useGoal.disabled === true, `p6 goal ${JSON.stringify(r.useGoal)}`);
        assert(/Awaiting acceptance|AWAITING_ACCEPTANCE/.test(r.useGoal.hint) && /HOLDING or WAITING_DECISION/.test(r.useGoal.hint), `p6 goal hint ${r.useGoal.hint}`);
        assert(r.steerAvailable === "false" && r.useSteer.disabled === true && /Awaiting acceptance|AWAITING_ACCEPTANCE/.test(r.useSteer.hint), `p6 steer ${JSON.stringify(r.useSteer)}`);
        assertNoRuntimeErrors(diag, { label: "S5-R01-p6" });
        assert(writesOf(diag).length === 0, "p6 writes");
        return r;
      });
      // decided + expired: composer remains editable/Copyable; no persistence claims.
      for (const [key, label] of [["steerCorrecting", "decided"], ["finalExpired", "expired"]]) {
        await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
          await openApproval(page, key);
          await fillNote(page, `Note on ${label} approval.`);
          const r = await readReview(page);
          assert(r.exists && r.visible && r.input.value === `Note on ${label} approval.`, `${label} composer ${JSON.stringify(r.input)}`);
          assert(r.copy.exists && r.copy.available === "true", `${label} copy unavailable`);
          assert(r.goalAvailable === "false", `${label} goal availability ${r.goalAvailable}`);
          if (label === "expired") assert(r.steerAvailable === "false", `expired steer availability ${r.steerAvailable}`);
          assertNoRuntimeErrors(diag, { label: `S5-R01-${label}` });
          assert(writesOf(diag).length === 0, `${label} writes`);
        });
      }
      return { enFiles: en.files.map((f) => f.path), p6GoalHint: p6.useGoal.hint, p6SteerHint: p6.useSteer.hint };
    }
  );

  // S5-R02: refs, line validation, bounds, dedupe, remove, text validation.
  await check(
    "S5-R02",
    "Review note refs/validation: file buttons append paths; path:Lx line refs (1..999999; invalid 0/1000000/-1/1.5/abc/empty → LINE_INVALID, no ref); remove; dedupe; max 12 (13th TOO_MANY_REFS); text >500 → TOO_LONG + counter; focus/line clear; no storage/server writes",
    "P0",
    async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        // File refs.
        await addFileRef(page, "web/index.html");
        await addFileRef(page, "web/styles.css");
        await addFileRef(page, "src/app.js");
        let r = await readReview(page);
        assert(JSON.stringify(r.refs.map((x) => x.ref)) === JSON.stringify(["web/index.html", "web/styles.css", "src/app.js"]), `file refs ${JSON.stringify(r.refs.map((x) => x.ref))}`);
        assert(r.refs[0].removeAction === "remove-ref", `remove action ${JSON.stringify(r.refs[0])}`);
        // Duplicate file ref is a no-op.
        await addFileRef(page, "web/index.html");
        r = await readReview(page);
        assert(r.refs.length === 3, `dedupe file ${r.refs.length}`);
        // Valid line ref.
        await addLineRef(page, "web/styles.css", 41);
        r = await readReview(page);
        assert(r.refs.map((x) => x.ref).includes("web/styles.css:L41"), `line ref missing ${JSON.stringify(r.refs.map((x) => x.ref))}`);
        assert(r.line.value === "", `line input not cleared: ${r.line.value}`);
        assert(r.activeId === "consoleReviewNoteLine", `focus not in line input: ${r.activeId}`);
        // Invalid line values.
        const invalids = ["0", "1000000", "-1", "1.5", "abc", ""];
        const invalidSeen = [];
        for (const bad of invalids) {
          await page.locator("#consoleReviewNoteLine").fill(bad);
          await page.locator("#consoleReviewNoteAddRef").click();
          await page.waitForTimeout(120);
          r = await readReview(page);
          assert(r.error.visible && r.error.code === "LINE_INVALID", `invalid ${JSON.stringify(bad)}: ${JSON.stringify(r.error)}`);
          assert(/1 and 999999/.test(r.error.text), `invalid line copy ${r.error.text}`);
          invalidSeen.push(bad);
        }
        const refsAfterInvalid = (await readReview(page)).refs.map((x) => x.ref);
        assert(refsAfterInvalid.length === 4, `invalid changed refs ${JSON.stringify(refsAfterInvalid)}`);
        // Dedupe line ref.
        await addLineRef(page, "web/styles.css", 41);
        r = await readReview(page);
        assert(r.refs.length === 4, `dedupe line ${r.refs.length}`);
        // Remove ref.
        await removeRef(page, "web/index.html");
        r = await readReview(page);
        assert(!r.refs.map((x) => x.ref).includes("web/index.html") && r.refs.length === 3, `remove failed ${JSON.stringify(r.refs.map((x) => x.ref))}`);
        // Max 12 refs: add 9 more -> 12; then 13th fails.
        for (let i = 0; i < 9; i += 1) await addLineRef(page, "web/styles.css", 100 + i);
        r = await readReview(page);
        assert(r.refs.length === 12, `max refs ${r.refs.length} ${JSON.stringify(r.refs.map((x) => x.ref))}`);
        await addLineRef(page, "web/styles.css", 200);
        r = await readReview(page);
        assert(r.error.visible && r.error.code === "TOO_MANY_REFS", `13th ref error ${JSON.stringify(r.error)}`);
        assert(r.refs.length === 12, `13th ref appended ${r.refs.length}`);
        // Text length validation: >500 via DOM input event.
        await page.evaluate(() => {
          const el = document.querySelector("#consoleReviewNoteInput");
          el.value = "x".repeat(501);
          el.dispatchEvent(new Event("input", { bubbles: true }));
        });
        await page.waitForTimeout(200);
        r = await readReview(page);
        assert(r.error.visible && r.error.code === "TOO_LONG", `too long error ${JSON.stringify(r.error)}`);
        assert(r.count === "501 / 500", `too long count ${r.count}`);
        assert(/500 characters/.test(r.error.text), `too long copy ${r.error.text}`);
        await fillNote(page, "y".repeat(500));
        r = await readReview(page);
        assert(r.count === "500 / 500" && !r.error.visible, `500 ok ${r.count}/${JSON.stringify(r.error)}`);
        assertNoRuntimeErrors(diag, { label: "S5-R02" });
        assert(writesOf(diag).length === 0, `writes ${JSON.stringify(writesOf(diag))}`);
        return { invalidSeen, refs: r.refs.map((x) => x.ref), tooLongCount: "501 / 500", maxRefs: 12 };
      });
    }
  );

  // S5-R03: copy note (clipboard/fallback/empty/failure, no external calls).
  await check(
    "S5-R03",
    "Copy note: composed text + References block to clipboard; copied feedback/aria-live; empty note+refs → empty state (no clipboard call); failure → failed feedback + fallback; zh labels/feedback; zero network/external calls and zero writes",
    "P0",
    async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        // Empty copy.
        await page.evaluate(() => {
          window.__clip = { calls: [] };
          Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { window.__clip.calls.push(t); } } });
        });
        await page.locator("#consoleReviewNoteCopy").click();
        await page.waitForTimeout(250);
        let r = await readReview(page);
        assert(r.status.copyState === "empty" && /Nothing to copy yet/.test(r.status.text), `empty copy ${JSON.stringify(r.status)}`);
        assert((await page.evaluate(() => window.__clip.calls.length)) === 0, "clipboard called on empty");
        // Content copy.
        await fillNote(page, NOTE_SHORT);
        await addFileRef(page, "web/index.html");
        await addLineRef(page, "web/styles.css", 41);
        await page.evaluate(() => { window.__clip.calls = []; });
        const requestsBefore = diag.requests.length;
        await page.locator("#consoleReviewNoteCopy").click();
        await page.waitForFunction(() => document.querySelector("#consoleReviewNoteStatus")?.getAttribute("data-copy-state") === "copied", null, { timeout: 5000 });
        r = await readReview(page);
        const calls = await page.evaluate(() => window.__clip.calls);
        const want = composed(NOTE_SHORT, ["web/index.html", "web/styles.css:L41"]);
        assert(calls.length === 1 && calls[0] === want, `clipboard ${JSON.stringify(calls)} != ${JSON.stringify(want)}`);
        assert(r.status.copyState === "copied" && r.status.text === "Copied note to clipboard." && r.status.ariaLive === "polite", `copied status ${JSON.stringify(r.status)}`);
        assert(diag.requests.length === requestsBefore, `network during copy: ${JSON.stringify(diag.requests.slice(requestsBefore))}`);
        // Failure path: clipboard rejects + execCommand fallback fails.
        await page.evaluate(() => {
          Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async () => { throw new Error("denied"); } } });
          document.execCommand = () => false;
        });
        await page.locator("#consoleReviewNoteCopy").click();
        await page.waitForFunction(() => document.querySelector("#consoleReviewNoteStatus")?.getAttribute("data-copy-state") === "failed", null, { timeout: 5000 });
        r = await readReview(page);
        assert(r.status.copyState === "failed" && /Copy failed/.test(r.status.text), `failed status ${JSON.stringify(r.status)}`);
        assertNoRuntimeErrors(diag, { label: "S5-R03" });
        assert(writesOf(diag).length === 0, "copy writes");
        return { copied: calls[0], copiedStatus: r.status.copyState, empty: "empty", failed: "failed" };
      });
    }
  );

  // S5-R04: Use in goal revision reason (enabled/disabled/bounded/no submit/refresh).
  await check(
    "S5-R04",
    "Use in goal revision reason: enabled on reviewA1 (WAITING_DECISION) + p3Waiting; appends composed note+refs to P3 draft reason (bounded 512, base kept), reveals/focuses #consoleGoalReason, marks dirty, status; never submits/compiles/POSTs; disabled with phase hint on p6Acceptance; empty-note hint; 5s refresh retains; 0 writes",
    "P0",
    async () => {
      const applied = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        const before = await readReview(page);
        const baseReason = before.goalReason ?? "";
        const baseSteer = before.steerInput;
        await fillNote(page, NOTE_LONG_GOAL);
        await addFileRef(page, "web/index.html");
        await addLineRef(page, "web/styles.css", 41);
        const requestsBefore = diag.requests.length;
        await page.locator("#consoleReviewNoteUseGoal").click();
        await page.waitForFunction(() => {
          const r = document.querySelector("#consoleGoalReason");
          return Boolean(r && String(r.value || "").includes("web/index.html"));
        }, null, { timeout: 10000 });
        await page.waitForTimeout(350);
        const after = await readReview(page);
        const flat = flattenNote(NOTE_LONG_GOAL, ["web/index.html", "web/styles.css:L41"]);
        const expected = baseReason ? `${baseReason} · ${flat}`.slice(0, 512) : flat.slice(0, 512);
        assert(after.goalReason === expected, `goal reason mismatch\ngot: ${JSON.stringify(after.goalReason)}\nwant: ${JSON.stringify(expected)}`);
        assert(!after.goalReason.includes("\n"), "goal reason must stay single-line");
        assert(after.goalSectionVisible, "goal section not revealed");
        assert(after.activeId === "consoleGoalReason", `focus ${after.activeId}`);
        assert(after.status.text === "Added to the goal revision reason draft (not submitted).", `goal status ${after.status.text}`);
        assert(after.input.value === NOTE_LONG_GOAL && after.refs.length === 2, "note/refs lost after use-goal");
        assert(after.steerInput === baseSteer, "steer changed by use-goal");
        const newReqs = diag.requests.slice(requestsBefore);
        assert(newReqs.every((r) => r.method === "GET" || r.method === "HEAD"), `use-goal issued non-GET: ${JSON.stringify(newReqs)}`);
        // 5s refresh retains note/refs/goal reason/focus.
        await page.waitForTimeout(5800);
        const refreshed = await readReview(page);
        assert(refreshed.input.value === NOTE_LONG_GOAL, `refresh lost note: ${JSON.stringify(refreshed.input.value)}`);
        assert(JSON.stringify(refreshed.refs.map((x) => x.ref)) === JSON.stringify(["web/index.html", "web/styles.css:L41"]), `refresh refs ${JSON.stringify(refreshed.refs)}`);
        assert(refreshed.goalReason === expected, "refresh lost goal reason");
        assert(["consoleGoalReason", "consoleReviewNoteInput"].includes(refreshed.activeId) || refreshed.activeInReview, `refresh lost focus: ${refreshed.activeId}`);
        assertNoRuntimeErrors(diag, { label: "S5-R04" });
        assert(writesOf(diag).length === 0, "use-goal writes");
        return { baseReason, goalReason: after.goalReason, focus: after.activeId, refreshedFocus: refreshed.activeId };
      });
      // Bounded append (512): 500-char note + preview ref exceeds 512 → clipped with ellipsis; base kept.
      const bounded = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        const before = await readReview(page);
        const baseReason = before.goalReason ?? "";
        await fillNote(page, "N".repeat(500));
        await addFileRef(page, "web/index.html");
        await page.locator("#consoleReviewNoteUseGoal").click();
        await page.waitForFunction(() => {
          const r = document.querySelector("#consoleGoalReason");
          return Boolean(r && String(r.value || "").length > 0 && String(r.value || "").includes("N"));
        }, null, { timeout: 10000 });
        await page.waitForTimeout(250);
        const after = await readReview(page);
        assert(after.goalReason.length === 512, `bounded goal reason length ${after.goalReason.length}`);
        assert(after.goalReason.endsWith("…"), "bounded goal reason should end with ellipsis");
        if (baseReason) assert(after.goalReason.startsWith(baseReason), "base goal reason not kept");
        else assert(after.goalReason.startsWith("N".repeat(40)), "bounded note not kept");
        assertNoRuntimeErrors(diag, { label: "S5-R04-bounded" });
        assert(writesOf(diag).length === 0, "bounded writes");
        return { baseReason: baseReason?.slice(0, 40), length: after.goalReason.length };
      });
      // Disabled on p6Acceptance + empty note state.
      await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "p6Acceptance");
        let r = await readReview(page);
        assert(r.useGoal.disabled === true && r.useGoal.available === "false" && /Awaiting acceptance|AWAITING_ACCEPTANCE/.test(r.useGoal.hint), `p6 empty goal hint ${JSON.stringify(r.useGoal)}`);
        await fillNote(page, "Note.");
        r = await readReview(page);
        assert(r.useGoal.disabled === true && /Awaiting acceptance|AWAITING_ACCEPTANCE/.test(r.useGoal.hint), `p6 goal still enabled/hint: ${JSON.stringify(r.useGoal)}`);
        const reasonBefore = r.goalReason;
        await page.locator("#consoleReviewNoteUseGoal").click({ force: true }).catch(() => {});
        await page.waitForTimeout(300);
        const after = await readReview(page);
        assert(after.goalReason === reasonBefore, "disabled goal action changed reason");
        assertNoRuntimeErrors(diag, { label: "S5-R04-disabled" });
        assert(writesOf(diag).length === 0, "disabled writes");
      });
      return { applied, bounded };
    }
  );

  // S5-R05: Use in steer instruction (route-mocked RUNNING; bounded; no send).
  await check(
    "S5-R05",
    "Use in steer instruction: disabled with phase/reason hint in approval states; route-mocked RUNNING enables it; appends composed note+refs to #consoleSteerInput (bounded 4000), focuses input, updates counter, status; never sends/POSTs; 5s refresh retains; 0 writes",
    "P0",
    async () => {
      const disabled = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        await fillNote(page, "Note.");
        const r = await readReview(page);
        assert(r.steerAvailable === "false" && r.useSteer.disabled === true && r.useSteer.denial, `steer not disabled ${JSON.stringify(r.useSteer)}`);
        assert(/Waiting for decision|WAITING_DECISION/.test(r.useSteer.hint) && /does not allow steer/.test(r.useSteer.hint), `steer hint ${r.useSteer.hint}`);
        await page.locator("#consoleReviewNoteUseSteer").click({ force: true }).catch(() => {});
        await page.waitForTimeout(200);
        assertNoRuntimeErrors(diag, { label: "S5-R05-disabled" });
        assert(writesOf(diag).length === 0, "disabled steer writes");
        return r.useSteer;
      });
      const enabled = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1", { steerRunning: true });
        const before = await readReview(page);
        assert(before.steerAvailable === "true" && before.useSteer.available === "true", `steer not available after mock: ${JSON.stringify(before.useSteer)}`);
        assert(before.goalAvailable === "false", `goal should be unavailable while RUNNING: ${before.goalAvailable}`);
        const baseSteer = before.steerInput ?? "";
        await fillNote(page, NOTE_LONG_GOAL);
        await addFileRef(page, "web/index.html");
        await addLineRef(page, "web/styles.css", 41);
        const requestsBefore = diag.requests.length;
        await page.locator("#consoleReviewNoteUseSteer").click();
        await page.waitForFunction(() => {
          const s = document.querySelector("#consoleSteerInput");
          return Boolean(s && String(s.value || "").includes("web/index.html"));
        }, null, { timeout: 10000 });
        await page.waitForTimeout(350);
        const after = await readReview(page);
        const want = composed(NOTE_LONG_GOAL, ["web/index.html", "web/styles.css:L41"]);
        const expected = baseSteer ? `${baseSteer}\n\n${want}` : want;
        assert(after.steerInput === expected, `steer mismatch\ngot: ${JSON.stringify(after.steerInput)}\nwant: ${JSON.stringify(expected)}`);
        assert(after.activeId === "consoleSteerInput", `steer focus ${after.activeId}`);
        assert(after.status.text === "Added to the steer instruction draft (not sent).", `steer status ${after.status.text}`);
        assert(/\/ 4000/.test(after.steerCount), `steer counter ${after.steerCount}`);
        const newReqs = diag.requests.slice(requestsBefore);
        assert(newReqs.every((r) => r.method === "GET" || r.method === "HEAD"), `use-steer issued non-GET: ${JSON.stringify(newReqs)}`);
        // 5s refresh retains steer draft + note/refs.
        await page.waitForTimeout(5800);
        const refreshed = await readReview(page);
        assert(refreshed.steerInput === expected, "refresh lost steer draft");
        assert(refreshed.input.value === NOTE_LONG_GOAL && refreshed.refs.length === 2, "refresh lost note/refs after steer");
        assertNoRuntimeErrors(diag, { label: "S5-R05-enabled" });
        assert(writesOf(diag).length === 0, "steer writes");
        return { focus: after.activeId, counter: after.steerCount, baseline: baseSteer };
      });
      // Bounded 4000: prefill steer instruction near the limit, then append.
      const bounded = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1", { steerRunning: true });
        // Stage 6A: steer lives in Goal & Controls; fill the pre-existing steer
        // draft there, then return to Approvals for the review note + Use action.
        await openWorkbenchTab(page, "goal");
        const input = page.locator("#consoleSteerInput");
        await input.waitFor({ state: "visible", timeout: 12000 });
        await input.fill("s".repeat(3990));
        await ensureReviewOpen(page);
        await fillNote(page, "Review note appended within limit.".repeat(8).slice(0, 400));
        await addFileRef(page, "web/index.html");
        await page.locator("#consoleReviewNoteUseSteer").click();
        await page.waitForFunction(() => {
          const s = document.querySelector("#consoleSteerInput");
          return Boolean(s && String(s.value || "").length > 3990 && String(s.value || "").endsWith("…"));
        }, null, { timeout: 10000 });
        await page.waitForTimeout(300);
        const r = await readReview(page);
        assert(r.steerInput.length === 4000, `steer length ${r.steerInput.length}`);
        assert(r.steerInput.startsWith("s".repeat(3990)), "base steer instruction lost");
        assert(r.steerInput.endsWith("…"), "bounded steer append should end with ellipsis");
        assertNoRuntimeErrors(diag, { label: "S5-R05-bounded" });
        assert(writesOf(diag).length === 0, "bounded steer writes");
        return { length: r.steerInput.length };
      });
      return { disabled, enabled, bounded };
    }
  );

  // S5-R06: 5s retention, task switch reset, in-memory only.
  await check(
    "S5-R06",
    "Review note state: 5s refresh retains note/refs/focus; per-approval state; task switch and Back/reload reset the composer; in-memory only (no localStorage/sessionStorage beyond prefs; no server write); decision untouched",
    "P0",
    async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        await fillNote(page, NOTE_SHORT);
        await addFileRef(page, "web/index.html");
        await addLineRef(page, "web/styles.css", 41);
        await page.locator("#consoleReviewNoteInput").focus();
        await page.waitForTimeout(5800);
        let r = await readReview(page);
        assert(r.input.value === NOTE_SHORT, `5s lost note: ${JSON.stringify(r.input.value)}`);
        assert(JSON.stringify(r.refs.map((x) => x.ref)) === JSON.stringify(["web/index.html", "web/styles.css:L41"]), `5s lost refs ${JSON.stringify(r.refs)}`);
        assert(r.activeId === "consoleReviewNoteInput", `5s lost focus: ${r.activeId}`);
        const storage1 = await page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort() }));
        assert(storage1.session.length === 0, `sessionStorage ${JSON.stringify(storage1.session)}`);
        assert(storage1.local.every((k) => k.startsWith("ac.ui.v1.")), `localStorage ${JSON.stringify(storage1.local)}`);
        const stored = await page.evaluate(() => JSON.stringify({ ...localStorage }));
        assert(!stored.includes(NOTE_SHORT), "note leaked into localStorage");
        // Task switch to p3Waiting: composer is empty.
        await page.goto(approvalUrl("p3Waiting"), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewNote")), null, { timeout: 15000 });
        await page.waitForTimeout(400);
        r = await readReview(page);
        assert(r.input.value === "" && r.refs.length === 0, `task switch did not reset: ${JSON.stringify({ t: r.input.value, r: r.refs })}`);
        // Back to reviewA1: reset (no cross-approval persistence).
        await page.goto(approvalUrl("reviewA1"), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewNote")), null, { timeout: 15000 });
        await page.waitForTimeout(400);
        r = await readReview(page);
        assert(r.input.value === "" && r.refs.length === 0, `return did not reset: ${JSON.stringify({ t: r.input.value, r: r.refs })}`);
        // Reload with content: in-memory only -> empty after reload.
        await fillNote(page, NOTE_SHORT);
        await addFileRef(page, "web/index.html");
        await page.reload({ waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewNote")), null, { timeout: 15000 });
        await page.waitForTimeout(400);
        r = await readReview(page);
        assert(r.input.value === "" && r.refs.length === 0, `reload kept note: ${JSON.stringify({ t: r.input.value, r: r.refs })}`);
        assertNoRuntimeErrors(diag, { label: "S5-R06" });
        assert(writesOf(diag).length === 0, `state writes ${JSON.stringify(writesOf(diag))}`);
        const approval = (await apiFetch("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
        assert((approval.decisions || []).length === 0, "reviewA1 decision unexpectedly recorded");
        return { refreshFocus: "retained", taskSwitchReset: true, reloadReset: true, storage: storage1 };
      });
    }
  );

  // S5-R07: decision POST body/idempotency unchanged with note present; real decision.
  let decisionLedger = null;
  await check(
    "S5-R07",
    "Decision parity with note present (Stage 7B): real CORRECT on reviewA1 sends 5-field body incl. reason = composed note+refs (no annotations); idempotency key ui-decision:<approvalId>:<choice>:<approvalRev>:<taskRev>; server state 1/2; carol queue 16→15; reason visible in decision/history, overview excludes it; 1 write only",
    "P0",
    async () => {
      const beforeApproval = (await apiFetch("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
      const beforeOverview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      const result = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await openApproval(page, "reviewA1");
        await fillNote(page, NOTE_LONG_GOAL);
        await addFileRef(page, "web/index.html");
        await addLineRef(page, "web/styles.css", 41);
        const reqPromise = page.waitForRequest((r) => r.method() === "POST" && new URL(r.url()).pathname === `/api/v1/approvals/${approvalId("reviewA1")}/decisions`, { timeout: 15000 });
        const respPromise = page.waitForResponse((r) => r.request().method() === "POST" && new URL(r.url()).pathname === `/api/v1/approvals/${approvalId("reviewA1")}/decisions`, { timeout: 15000 });
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CORRECT"]').click();
        const req = await reqPromise;
        const resp = await respPromise;
        const body = req.postDataJSON();
        const idem = req.headers()["idempotency-key"] || "";
        const expectedKey = `ui-decision:${approvalId("reviewA1")}:CORRECT:${beforeApproval.approvalRev}:${beforeApproval.taskRev}`;
        const expectedReason = composed(NOTE_LONG_GOAL, ["web/index.html", "web/styles.css:L41"]);
        assert(JSON.stringify(Object.keys(body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev", "reason"]), `decision body keys ${JSON.stringify(Object.keys(body))}`);
        assert(body.choice === "CORRECT", `choice ${body.choice}`);
        assert(body.reason === expectedReason, `reason mismatch (7B): ${JSON.stringify(body.reason)} != ${JSON.stringify(expectedReason)}`);
        assert(body.expectedApprovalRev === beforeApproval.approvalRev && body.expectedTaskRev === beforeApproval.taskRev, `revs ${JSON.stringify(body)} vs ${JSON.stringify({ a: beforeApproval.approvalRev, t: beforeApproval.taskRev })}`);
        assert(body.boundDigest === beforeApproval.boundDigest, "boundDigest mismatch");
        // Stage 7B: the review-note batch is intentionally sent as the decision reason; no other note/annotation fields exist.
        assert(!/annotations?|note|reviewNote/i.test(JSON.stringify(Object.keys(body))), `unexpected note/annotation fields in decision body: ${JSON.stringify(Object.keys(body))}`);
        assert(idem === expectedKey, `idempotency key ${idem} != ${expectedKey}`);
        assert(resp.status() === 200 || resp.status() === 201, `decision response ${resp.status()}`);
        await page.waitForFunction(() => /1\s*\/\s*2|1 of 2|1\/2/.test(document.body.innerText || ""), null, { timeout: 10000 }).catch(() => {});
        await page.waitForTimeout(600);
        // Reload: note composer empty; decision shown; no note persisted.
        await page.reload({ waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewNote")), null, { timeout: 15000 });
        await page.waitForTimeout(450);
        const r = await readReview(page);
        assert(r.input.value === "" && r.refs.length === 0, `note persisted across reload: ${JSON.stringify({ t: r.input.value, r: r.refs })}`);
        const decisions = await page.evaluate(() => [...document.querySelectorAll("[data-decision-row]")].map((el) => ({ actor: el.getAttribute("data-actor"), choice: el.getAttribute("data-choice"), text: (el.textContent || "").trim() })));
        assert(decisions.some((d) => d.choice === "CORRECT" && /carol/.test(d.actor || "")), `decision row missing ${JSON.stringify(decisions)}`);
        // Stage 7B: the submitted batch is the persisted decision reason and is rendered in history.
        assert(decisions.some((d) => d.choice === "CORRECT" && /Reviewer reason/.test(d.text || "") && /References/.test(d.text || "")), `reasoned decision row missing ${JSON.stringify(decisions)}`);
        const writes = writesOf(diag);
        assert(writes.length === 1, `expected exactly 1 write, got ${JSON.stringify(writes)}`);
        assertNoRuntimeErrors(diag, { label: "S5-R07" });
        return { request: { body, idempotencyKey: idem, status: resp.status() }, decisions, writes: writes.length };
      });
      const afterApproval = (await apiFetch("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
      const afterOverview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      assert(afterApproval.state === "PENDING" && afterApproval.decisionCount === 1 && afterApproval.approvalsRemaining === 1, `approval after ${JSON.stringify({ s: afterApproval.state, c: afterApproval.decisionCount, r: afterApproval.approvalsRemaining })}`);
      const dec = afterApproval.decisions?.[0] || {};
      assert(dec.choice === "CORRECT" && /carol/.test(dec.actor || ""), `decision ${JSON.stringify(dec)}`);
      assert(dec.reason === composed(NOTE_LONG_GOAL, ["web/index.html", "web/styles.css:L41"]), `decision reason (7B) ${JSON.stringify(dec.reason)}`);
      assert(!Object.keys(dec).some((k) => /annotation|note/i.test(k)), `decision has note/annotation fields: ${JSON.stringify(dec)}`);
      assert(!JSON.stringify(afterOverview).includes(NOTE_LONG_GOAL), "reason leaked into overview (7B says overview excludes reason)");
      assert(afterOverview.approvals.pending === beforeOverview.approvals.pending, `pending ${beforeOverview.approvals.pending}→${afterOverview.approvals.pending}`);
      assert(afterOverview.approvals.partiallyApproved === beforeOverview.approvals.partiallyApproved + 1, `partial ${beforeOverview.approvals.partiallyApproved}→${afterOverview.approvals.partiallyApproved}`);
      // carol's own CORRECT decision removes reviewA1 from her approvable queue (still PENDING 1/2 in the DB).
      assert(afterOverview.queue.length === beforeOverview.queue.length - 1, `queue ${beforeOverview.queue.length}→${afterOverview.queue.length}`);
      assert(afterOverview.queue.every((q) => q.approvalId !== approvalId("reviewA1")), "reviewA1 still in carol queue after own decision");
      decisionLedger = { before: { pending: beforeOverview.approvals.pending, queue: beforeOverview.queue.length, recorded: beforeOverview.approvals.decisions.recorded, partial: beforeOverview.approvals.partiallyApproved }, after: { pending: afterOverview.approvals.pending, queue: afterOverview.queue.length, recorded: afterOverview.approvals.decisions.recorded, partial: afterOverview.approvals.partiallyApproved }, decision: dec, result };
      return decisionLedger;
    }
  );

  // S5-P01: Stage 8 default IA moves the Needs entry from the hidden legacy
  // #consolePendingIndicator pill to the single topbar "Needs you (N)" link.
  // On a 503 overview the topbar count stays 0 and the Needs view + dock show
  // the explicit "Queue unavailable" error/Retry (never the empty state).
  await check(
    "S5-P01",
    "P2 queue unavailable (Stage 8 IA): overview 503 + no data → topbar #consoleTopbarNeeds is visible with count 0 (legacy #consolePendingIndicator is hidden), the Needs view shows 'Queue unavailable'/'队列不可用' (#consoleNeedsSectionError, state unavailable, count '—', Retry, no rows/empty copy), and the Needs dock still reports error+Retry; empty queue → Needs view empty state ('No approvals are waiting for you right now.', not Queue unavailable) and topbar count 0; normal → topbar 'Needs you (N)' (N from server overview: 16 before R07, 15 after R07's own decision) and Needs rows N; 1440/390/320; 0 writes",
    "P0",
    async () => {
      const errorEn = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) });
        });
        await page.goto(tasksUrl(), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => {
          const el = document.querySelector("#consolePendingIndicator");
          return Boolean(el && el.getAttribute("data-unavailable") === "true");
        }, null, { timeout: 20000 });
        await page.waitForTimeout(500);
        const g = await readGeneral(page);
        assert(g.topbarNeeds && g.topbarNeeds.visible, `topbar Needs entry missing: ${JSON.stringify(g.topbarNeeds)}`);
        assert(g.topbarNeeds.count === "0" && g.topbarNeeds.countAttr === "0", `topbar needs count ${JSON.stringify(g.topbarNeeds)}`);
        assert(!g.indicator.visible, "legacy #consolePendingIndicator should be hidden in the Stage 8 default layer");
        assert(!/Needs you \(0\).*Nothing waiting/i.test(g.texts.body), "error state must not become the normal empty state");
        // Stage 8: topbar Needs navigates to the Needs view where the
        // queue-unavailable error + Retry are explicit and visible.
        await page.locator("#consoleTopbarNeeds").click();
        await page.waitForFunction(() => {
          const s = document.querySelector('[data-section="needs"]');
          const err = document.querySelector("#consoleNeedsSectionError");
          return Boolean(s && s.getAttribute("data-needs-state") === "unavailable" && err && err.getClientRects().length > 0 && /Queue unavailable/.test(err.textContent || ""));
        }, null, { timeout: 20000 });
        await page.waitForTimeout(450);
        const n = await readGeneral(page);
        assert(n.needsSectionState === "unavailable", `needs state ${n.needsSectionState}`);
        assert(n.needsError.visible && /Queue unavailable/.test(n.needsError.text) && n.needsError.role === "alert" && n.needsError.code === "QUEUE_UNAVAILABLE", `needs error ${JSON.stringify(n.needsError)}`);
        assert(/—|-/.test(n.topbarNeeds.count) || n.topbarNeeds.count === "0", `needs count label ${JSON.stringify(n.topbarNeeds)}`);
        assert(n.needsRetry && n.needsOpenDock, `needs Retry/open-dock missing ${JSON.stringify({ r: n.needsRetry, d: n.needsOpenDock })}`);
        assert(n.needsListRows === 0, `needs rows in unavailable state ${n.needsListRows}`);
        // Dock still reports error + Retry.
        await page.locator("#consoleOpenNeedsDock").click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDock") && !document.querySelector("#consoleNeedsDock").hidden && document.querySelector("#consoleNeedsDockError")), null, { timeout: 12000 });
        await page.waitForTimeout(350);
        const d = await readGeneral(page);
        assert(d.dockOpen && d.dockError && d.dockRetry, `dock error/retry ${JSON.stringify({ o: d.dockOpen, e: d.dockError, r: d.dockRetry })}`);
        const dockText = await page.locator("#consoleNeedsDockPanel").innerText();
        assert(/unavailable|error|retry/i.test(dockText) && /Retry/i.test(dockText), `dock copy ${dockText.slice(0, 160)}`);
        assertNoRuntimeErrors(diag, { allow503: true, label: "S5-P01-error-en" });
        assert(writesOf(diag).length === 0, "error writes");
        return { topbarNeeds: g.topbarNeeds, needsError: n.needsError };
      });
      const errorZh = await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page, diag) => {
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) });
        });
        await page.goto(tasksUrl({ lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => document.querySelector("#consolePendingIndicator")?.getAttribute("data-unavailable") === "true", null, { timeout: 20000 });
        await page.waitForTimeout(400);
        const g = await readGeneral(page);
        assert(g.topbarNeeds && g.topbarNeeds.visible && g.topbarNeeds.count === "0", JSON.stringify(g.topbarNeeds));
        await page.locator("#consoleTopbarNeeds").click();
        await page.waitForFunction(() => {
          const err = document.querySelector("#consoleNeedsSectionError");
          return Boolean(err && err.getClientRects().length > 0 && /队列不可用/.test(err.textContent || ""));
        }, null, { timeout: 20000 });
        await page.waitForTimeout(400);
        const n = await readGeneral(page);
        assert(n.needsSectionState === "unavailable" && n.needsError.visible && /队列不可用/.test(n.needsError.text) && n.needsRetry, JSON.stringify({ s: n.needsSectionState, e: n.needsError, r: n.needsRetry }));
        assert(n.needsListRows === 0, `zh needs rows in unavailable state ${n.needsListRows}`);
        const layout = await layoutAudit(page);
        assert(!layout.horizontalOverflow && layout.topbarOverlaps.length === 0, `zh 390 layout ${JSON.stringify({ o: layout.horizontalOverflow, t: layout.topbarOverlaps.length })}`);
        assertNoRuntimeErrors(diag, { allow503: true, label: "S5-P01-error-zh" });
        assert(writesOf(diag).length === 0, "zh writes");
        return { topbarNeeds: g.topbarNeeds, needsError: n.needsError };
      });
      // Empty queue (valid data) → Stage 8 Needs empty state; normal → topbar "Needs you (N)".
      const empty = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.route("**/api/v1/projects/P9/overview", async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          const response = await route.fetch();
          const body = await response.json();
          body.queue = [];
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await page.goto(tasksUrl(), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => {
          const el = document.querySelector("#consoleTopbarNeeds");
          const c = document.querySelector("#consoleNeedsCount");
          return Boolean(el && el.getClientRects().length > 0 && c && c.textContent.trim() === "0");
        }, null, { timeout: 20000 });
        await page.waitForTimeout(350);
        const g = await readGeneral(page);
        assert(g.topbarNeeds.visible && g.topbarNeeds.count === "0" && g.topbarNeeds.countAttr === "0", JSON.stringify(g.topbarNeeds));
        await page.locator("#consoleTopbarNeeds").click();
        await page.waitForFunction(() => document.querySelector('[data-section="needs"]')?.getAttribute("data-needs-state") === "empty", null, { timeout: 20000 });
        await page.waitForTimeout(400);
        const e = await readGeneral(page);
        assert(e.needsSectionState === "empty", `empty needs state ${e.needsSectionState}`);
        assert(!e.needsError.visible, `empty queue must not show unavailable error: ${JSON.stringify(e.needsError)}`);
        assert(e.needsListRows === 0, `empty needs rows ${e.needsListRows}`);
        const emptyText = await page.locator('[data-section="needs"]').innerText();
        assert(/No approvals are waiting for you right now\./.test(emptyText) && !/Queue unavailable/.test(emptyText), `empty needs copy ${emptyText.slice(0, 200)}`);
        assertNoRuntimeErrors(diag, { label: "S5-P01-empty" });
        return { topbarNeeds: g.topbarNeeds, needsState: e.needsSectionState };
      });
      // Expected normal count is read from the server overview: 16 on a fresh fixture, 15 if R07's own
      // decision already ran (carol's own decision removes reviewA1 from her approvable queue).
      const liveOverview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      const expectedCount = liveOverview.queue.length;
      const normal = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(tasksUrl(), { waitUntil: "domcontentloaded" });
        await page.waitForFunction((want) => {
          const el = document.querySelector("#consoleTopbarNeeds");
          const c = document.querySelector("#consoleNeedsCount");
          return Boolean(el && el.getClientRects().length > 0 && c && Number(c.textContent.trim()) === want && el.getAttribute("data-count") === String(want));
        }, expectedCount, { timeout: 20000 });
        await page.waitForTimeout(350);
        const g = await readGeneral(page);
        assert(g.topbarNeeds.visible && g.topbarNeeds.text === `Needs you (${expectedCount})` && g.topbarNeeds.ariaLabel === `Needs you (${expectedCount})` && g.topbarNeeds.count === String(expectedCount), JSON.stringify(g.topbarNeeds));
        await page.locator("#consoleTopbarNeeds").click();
        await page.waitForFunction((want) => document.querySelectorAll("#consoleNeedsList [data-needs-row]").length === want, expectedCount, { timeout: 20000 });
        await page.waitForTimeout(350);
        const n = await readGeneral(page);
        assert(n.needsSectionState === "rows" && n.needsListRows === expectedCount && !n.needsError.visible, `normal needs ${JSON.stringify({ s: n.needsSectionState, rows: n.needsListRows, e: n.needsError.visible })}`);
        assertNoRuntimeErrors(diag, { label: "S5-P01-normal" });
        return g.topbarNeeds;
      });
      artifacts.queueUnavailable = { errorEn, errorZh, empty, normal };
      return artifacts.queueUnavailable;
    }
  );

  // S5-P02: modifier gating for g/? shortcuts.
  await check(
    "S5-P02",
    "P2 shortcut gating: Ctrl/Meta/Alt+g and Ctrl/Meta/Alt+? neither navigate nor open help and clear pending g; Ctrl/⌘+K still toggles palette; Shift+? still opens help; plain g sequences still navigate; editable/IME unchanged; 0 writes",
    "P0",
    async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.goto(urlFor(state, { project: "P9", task: taskId("s4Run01"), view: "workbench" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleWorkbenchNav") && document.querySelector("#consoleApprovalDetail") || document.querySelector("#consoleWorkbenchOverview")), null, { timeout: 20000 });
        await page.waitForTimeout(500);
        const baseUrl = page.url();
        const keyWith = async (mod, key) => {
          await page.keyboard.down(mod);
          await page.keyboard.press(key);
          await page.keyboard.up(mod);
          await page.waitForTimeout(350);
        };
        const results = [];
        // Ctrl/Meta/Alt+G, then plain d: if prefix had been set, g+d would navigate to Done.
        for (const mod of ["Control", "Meta", "Alt"]) {
          await keyWith(mod, "g");
          let g = await readGeneral(page);
          assert(!g.hintG, `${mod}+g set pending g hint`);
          await page.keyboard.press("d");
          await page.waitForTimeout(350);
          g = await readGeneral(page);
          assert(g.url === baseUrl && !/view=done/.test(g.url), `${mod}+g then d navigated to ${g.url}`);
          assert(g.workspaceVisible, `${mod}+g left workspace`);
          results.push(`${mod}+g no nav`);
        }
        // Ctrl/Meta/Alt+? must not open help.
        for (const mod of ["Control", "Meta", "Alt"]) {
          await keyWith(mod, "?");
          const g = await readGeneral(page);
          assert(!g.helpOpen, `${mod}+? opened help`);
          assert(g.url === baseUrl, `${mod}+? navigated ${g.url}`);
          results.push(`${mod}+? no help`);
        }
        // Shift+? opens help.
        await page.keyboard.down("Shift");
        await page.keyboard.press("?");
        await page.keyboard.up("Shift");
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleShortcutsDialog") && !document.querySelector("#consoleShortcutsDialog").hidden), null, { timeout: 8000 });
        let g = await readGeneral(page);
        assert(g.helpOpen, "Shift+? did not open help");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        results.push("Shift+? help");
        // Ctrl+K and Meta+K open palette; Escape closes.
        for (const mod of ["Control", "Meta"]) {
          await keyWith(mod, "k");
          await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden), null, { timeout: 8000 });
          g = await readGeneral(page);
          assert(g.paletteOpen, `${mod}+K did not open palette`);
          await page.keyboard.press("Escape");
          await page.waitForTimeout(300);
          results.push(`${mod}+K palette`);
        }
        // Plain g sequences still work: g+t -> tasks, g+o -> overview.
        await page.keyboard.press("g");
        await page.keyboard.press("t");
        await page.waitForFunction(() => {
          const view = document.querySelector("#consoleView");
          return Boolean(view && view.getAttribute("data-view") === "tasks" || document.querySelectorAll("[data-task-row]").length > 0);
        }, null, { timeout: 10000 });
        const afterT = await readGeneral(page);
        assert(/view=tasks/.test(afterT.url) || afterT.url !== baseUrl, `g+t did not navigate: ${afterT.url}`);
        await page.keyboard.press("g");
        await page.keyboard.press("o");
        await page.waitForTimeout(500);
        results.push("plain g+t/g+o");
        // Editable input: ? and g ignored while typing in an editable field.
        // Stage 8 keeps #consoleProject inside the profile menu; open it first
        // instead of focusing the hidden legacy layout input.
        assert(await openProfileMenu(page), "profile menu did not open for editable shortcut test");
        const editable = page.locator("#consoleProject");
        await editable.waitFor({ state: "visible", timeout: 6000 });
        await editable.focus();
        await page.keyboard.type("g?");
        await page.waitForTimeout(300);
        const e = await readGeneral(page);
        assert(!e.helpOpen, "? in editable opened help");
        assert(!e.paletteOpen, "g? in editable opened palette");
        assert(e.activeId === "consoleProject", `editable focus moved to ${e.activeId}`);
        await page.keyboard.press("Escape");
        await page.waitForTimeout(250);
        results.push("editable ignored");
        assertNoRuntimeErrors(diag, { label: "S5-P02" });
        assert(writesOf(diag).length === 0, "shortcut writes");
        return { results };
      });
    }
  );

  // S5-P03: Escape with pending g stays in workspace; other Esc unchanged.
  await check(
    "S5-P03",
    "P2 Escape with pending g: clears prefix, preventDefault/stopPropagation, stays in workspace (no Back/leave/navigation); Esc without pending g unchanged; overlay Esc still closes palette/help; 0 writes",
    "P0",
    async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        const wsUrl = urlFor(state, { project: "P9", task: taskId("s4Run01"), view: "workbench" });
        await page.goto(wsUrl, { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean((document.querySelector("#consoleWorkspaceTabs") || document.querySelector("#consoleWorkbenchNav")) && (document.querySelector("#consoleApprovalDetail") || document.querySelector("#consoleWorkbenchOverview")) && (document.querySelector('[role="tabpanel"][data-tab-panel]:not([hidden])') || document.querySelector("#consoleWorkbenchNav"))), null, { timeout: 20000 });
        await page.waitForTimeout(500);
        const baseUrl = page.url();
        await page.keyboard.press("g");
        await page.waitForFunction(() => {
          const h = document.querySelector("#consoleShortcutHint");
          return Boolean(h && !h.hidden);
        }, null, { timeout: 5000 });
        let g = await readGeneral(page);
        assert(g.hintG === true, "pending g hint not shown");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(450);
        g = await readGeneral(page);
        assert(g.hintG === false, "pending g hint not cleared by Escape");
        assert(g.url === baseUrl, `pending-g Escape navigated: ${g.url}`);
        assert(g.workspaceVisible, "pending-g Escape left workspace");
        assert(!g.helpOpen && !g.paletteOpen && !g.dockOpen, "pending-g Escape opened/left overlay");
        // Esc again with no pending g: stays too.
        await page.keyboard.press("Escape");
        await page.waitForTimeout(350);
        g = await readGeneral(page);
        assert(g.url === baseUrl && g.workspaceVisible, `second Escape changed state: ${g.url}`);
        // Overlay Esc unchanged.
        await page.keyboard.press("Control+k");
        await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden), null, { timeout: 8000 });
        await page.keyboard.press("Escape");
        await page.waitForTimeout(350);
        g = await readGeneral(page);
        assert(!g.paletteOpen && g.url === baseUrl && g.workspaceVisible, "palette Esc changed workspace");
        await page.keyboard.down("Shift");
        await page.keyboard.press("?");
        await page.keyboard.up("Shift");
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleShortcutsDialog") && !document.querySelector("#consoleShortcutsDialog").hidden), null, { timeout: 8000 });
        await page.keyboard.press("Escape");
        await page.waitForTimeout(350);
        g = await readGeneral(page);
        assert(!g.helpOpen && g.url === baseUrl && g.workspaceVisible, "help Esc changed workspace");
        // Pending g then a plain non-sequence key: stays too.
        await page.keyboard.press("g");
        await page.keyboard.press("Escape");
        await page.waitForTimeout(300);
        g = await readGeneral(page);
        assert(g.url === baseUrl && g.workspaceVisible, "pending-g Esc (2) left workspace");
        assertNoRuntimeErrors(diag, { label: "S5-P03" });
        assert(writesOf(diag).length === 0, "escape writes");
        return { url: g.url, workspaceVisible: g.workspaceVisible };
      });
    }
  );

  // S5-P04: blocked preflight (no positive/veto + no-decision) vs decidable/unknown.
  await check(
    "S5-P04",
    "P2 preflight: blocked approvals (self/expired/decided/revoked CORRECTION+FINAL) hide positive/veto and show 'No decision can be recorded now: …' (data-decidable=false, data-positive-choice=''); decidable N=1/N=2 0/2/N=2 1/2 unchanged (positive+veto, data-decidable=true); unknown kind CUSTOM keeps no-positive+veto; state/quorum/eligibility/bound-digest/revalidate retained; zh/en; 0 writes",
    "P0",
    async () => {
      const blocked = {};
      for (const [key, expect] of [["s4SelfMaker", "self"], ["finalExpired", "expired"], ["steerCorrecting", "decided"], ["finalRevoked", "revoked"], ["a1Expired", "expired-correction"]]) {
        await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
          await openApproval(page, key);
          const g = await readGeneral(page);
          const p = g.preflight;
          assert(p, `${key}: no preflight`);
          assert(p.decidable === "false", `${key}: decidable ${p.decidable}`);
          assert(p.positiveChoice === "", `${key}: positiveChoice ${p.positiveChoice}`);
          const ids = p.items.map((i) => i.id);
          assert(!ids.includes("positive") && !ids.includes("veto"), `${key}: positive/veto present ${JSON.stringify(ids)}`);
          assert(ids.includes("no-decision"), `${key}: no no-decision ${JSON.stringify(ids)}`);
          assert(/^No decision can be recorded now: .+\.$/.test(p.noDecision), `${key}: no-decision copy ${JSON.stringify(p.noDecision)}`);
          for (const required of ["state", "quorum", "eligibility", "bound-digest", "revalidate"]) assert(ids.includes(required), `${key}: missing ${required} in ${JSON.stringify(ids)}`);
          assert(p.boundDigest && p.boundDigest.length > 8, `${key}: boundDigest missing`);
          if (expect === "self") assert(ids.includes("self") && p.eligibility === "self_blocked", `${key}: ${JSON.stringify(ids)}/${p.eligibility}`);
          if (expect === "expired" || expect === "expired-correction") assert(ids.includes("expired") && p.eligibility === "expired", `${key}: ${JSON.stringify(ids)}/${p.eligibility}`);
          if (expect === "decided") assert(ids.includes("decided") && p.eligibility === "decided", `${key}: ${JSON.stringify(ids)}/${p.eligibility}`);
          assert(!/positive choice for/i.test(p.noDecision), `${key}: no-decision mentions positive`);
          assertNoRuntimeErrors(diag, { label: `S5-P04-${key}` });
          assert(writesOf(diag).length === 0, `${key}: writes`);
          blocked[key] = { items: ids, noDecision: p.noDecision, eligibility: p.eligibility, decidable: p.decidable };
        });
      }
      // zh blocked copy on 390.
      await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page, diag) => {
        await openApproval(page, "s4SelfMaker", { lang: "zh", theme: "dark" });
        const g = await readGeneral(page);
        assert(g.preflight.decidable === "false" && !g.preflight.items.some((i) => ["positive", "veto"].includes(i.id)), "zh blocked items");
        assert(/^当前无法记录决定：.+。$/.test(g.preflight.noDecision), `zh no-decision: ${JSON.stringify(g.preflight.noDecision)}`);
        const layout = await layoutAudit(page);
        assert(!layout.horizontalOverflow && layout.topbarOverlaps.length === 0, "zh blocked layout");
        assertNoRuntimeErrors(diag, { label: "S5-P04-zh" });
        assert(writesOf(diag).length === 0, "zh blocked writes");
      });
      const decidable = {};
      for (const [key, expectChoice, expectRemaining] of [["pendingMaker", "ACCEPT", null], ["pendingQuorumZero", "ACCEPT", null], ["s4PartialQuorum", "ACCEPT", "1"]]) {
        await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
          await openApproval(page, key);
          const g = await readGeneral(page);
          const p = g.preflight;
          assert(p.decidable === "true", `${key}: decidable ${p.decidable}`);
          assert(p.positiveChoice === expectChoice, `${key}: positiveChoice ${p.positiveChoice}`);
          const ids = p.items.map((i) => i.id);
          assert(ids.includes("positive") && ids.includes("veto") && !ids.includes("no-decision"), `${key}: items ${JSON.stringify(ids)}`);
          assert(/Positive choice for .*Accept[^()]*\(ACCEPT\)/.test(p.positive), `${key}: positive ${p.positive}`);
          assert(/veto/i.test(p.veto), `${key}: veto ${p.veto}`);
          const qtext = p.items.find((i) => i.id === "quorum").text;
          assert(qtext.startsWith(key === "pendingMaker" ? "Quorum: 1 required" : "Quorum: 2 required"), `${key}: quorum ${JSON.stringify(qtext)}`);
          for (const required of ["state", "quorum", "eligibility", "bound-digest", "revalidate"]) assert(ids.includes(required), `${key}: missing ${required}`);
          assertNoRuntimeErrors(diag, { label: `S5-P04-${key}` });
          assert(writesOf(diag).length === 0, `${key}: writes`);
          decidable[key] = { items: ids, positive: p.positive, veto: p.veto };
        });
      }
      // Unknown kind CUSTOM: decidable, no positive claim, veto present, no no-decision.
      await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await page.route(`**/api/v1/approvals/${approvalId("pendingMaker")}`, async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          const response = await route.fetch();
          const body = await response.json();
          body.kind = "CUSTOM";
          await route.fulfill({ response, body: JSON.stringify(body) });
        });
        await openApproval(page, "pendingMaker");
        const g = await readGeneral(page);
        const p = g.preflight;
        assert(p.decidable === "true" && p.positiveChoice === "", `unknown decidable/choice ${p.decidable}/${p.positiveChoice}`);
        const ids = p.items.map((i) => i.id);
        assert(ids.includes("positive") && ids.includes("veto") && !ids.includes("no-decision"), `unknown items ${JSON.stringify(ids)}`);
        assert(/No positive choice is mapped for approval kind/i.test(g.preflight.positive) && /CUSTOM/.test(g.preflight.positive) && !/Positive choice for/i.test(g.preflight.positive), `unknown positive claim ${g.preflight.positive}`);
        assertNoRuntimeErrors(diag, { label: "S5-P04-unknown" });
        assert(writesOf(diag).length === 0, "unknown writes");
        decidable.unknown = { items: ids, positive: g.preflight.positive, veto: g.preflight.veto };
      });
      artifacts.preflightP2 = { blocked, decidable };
      return artifacts.preflightP2;
    }
  );

  // S5-L01: layout/reflow across Stage 5 screens.
  if (!NO_LAYOUT) {
    await check(
      "S5-L01",
      "Layout/reflow: 13 Stage 5 screens × 1440/1024/390(en)/390(dark zh)/320 + 200% zoom (720×450 on 5, 640×450 dark/zh on 2) = 72 views: 0 horizontal overflow, 0 clipped primary, 0 topbar overlap, 0 mobile <44px native targets at 390/320; review note/refs/actions, preflight blocked/decidable, queue-unavailable topbar Needs entry fit; legacy intact",
      "P0",
      async () => {
        const baseNames = ["1440x900-light-en", "1024x768-light-en", "390x844-light-en", "390x844-dark-zh", "320x700-light-en"];
        const zoomLight = ["review-a1-preview", "review-a1-note", "p2-preflight-self", "p2-preflight-unknown", "review-p3-unavailable"];
        const zoomDark = ["review-p3-applied", "p2-preflight-expired"];
        const views = [];
        const failuresLocal = [];
        for (const screen of STAGE5_SCREENS) {
          const configs = STAGE5_CAPTURE_CONFIGS.filter((c) => baseNames.includes(c.name) || (c.name === "720x450-light-en-zoom200" && zoomLight.includes(screen.name)) || (c.name === "640x450-dark-zh-zoom200" && zoomDark.includes(screen.name)));
          for (const cfg of configs) {
            const label = `${screen.name}/${cfg.name}`;
            console.log(`  [S5-L01] view ${label}`);
            const { context, page, diag } = await openActorPage(browser, state, screen.actor, { viewport: cfg.viewport, lang: cfg.lang, theme: cfg.theme });
            try {
              await gotoStage5Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
              if (screen.prepare) await prepareStage5Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
              await settle(page, { waitMs: 350 });
              const audit = await layoutAudit(page);
              const issues = [];
              if (audit.horizontalOverflow) issues.push(`overflow ${audit.overflowPx}px`);
              if (audit.primaryClipped.length) issues.push(`clipped ${audit.primaryClipped.length}: ${audit.primaryClipped.slice(0, 3).map((x) => x.text || x.selector || x.tag).join("|")}`);
              if (audit.topbarOverlaps.length) issues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
              if (cfg.viewport.width <= 390 && audit.smallConsoleTargets.length) issues.push(`<44px ${audit.smallConsoleTargets.length}: ${audit.smallConsoleTargets.slice(0, 5).map((x) => x.text || x.selector || x.tag).join("|")}`);
              // Review note/actions must not be clipped or zero-sized.
              const note = await page.evaluate(() => {
                const q = (s) => document.querySelector(s);
                const vis = (el) => {
      if (!el) return false;
      const panel = el.closest("[data-tab-panel]");
      const tabHidden = Boolean(panel && panel.hidden);
      const hiddenAnc = el.closest("[hidden]");
      if (hiddenAnc && (!panel || hiddenAnc !== panel)) return false;
      const cs = getComputedStyle(el);
      if (cs.display === "none" || cs.visibility === "hidden") return false;
      if (tabHidden) return true;
      return el.getBoundingClientRect().height > 0;
    };
                const vw = window.innerWidth;
                const box = (sel) => {
                  const el = q(sel);
                  if (!vis(el)) return null;
                  const r = el.getBoundingClientRect();
                  const panel = el.closest("[data-tab-panel]");
                  return { left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width), height: Math.round(r.height), fits: r.left >= -1 && r.right <= vw + 1, inActiveTab: Boolean(!panel || !panel.hidden) };
                };
                return {
                  section: box("#consoleReviewNote"),
                  input: box("#consoleReviewNoteInput"),
                  copy: box("#consoleReviewNoteCopy"),
                  useGoal: box("#consoleReviewNoteUseGoal"),
                  useSteer: box("#consoleReviewNoteUseSteer"),
                  goalReason: box("#consoleGoalReason"),
                  refs: [...document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]")].map((el) => { const r = el.getBoundingClientRect(); return { left: Math.round(r.left), right: Math.round(r.right), fits: r.left >= -1 && r.right <= vw + 1 }; }),
                  indicator: box("#consolePendingIndicator"),
                  needsEntry: box("#consoleTopbarNeeds"),
                  preflight: box("#consoleApprovalPreflight"),
                  overflow: document.documentElement.scrollWidth - window.innerWidth,
                };
              });
              // Stage 6A: preview/review note are in Approvals, but review-p3-applied
              // ends on the Goal & Controls tab (Use in goal switches tabs). Only enforce
              // in-active-tab boxes; for that screen verify the goal reason instead.
              if (screen.prepare === "review-p3") {
                if (!note.goalReason || !note.goalReason.inActiveTab || !note.goalReason.fits || note.goalReason.width < 120) issues.push(`goal reason box ${JSON.stringify(note.goalReason)}`);
              } else {
                if (note.section && note.section.inActiveTab && !note.section.fits) issues.push(`review section clipped ${JSON.stringify(note.section)}`);
                if (note.input && note.input.inActiveTab && (!note.input.fits || note.input.width < 120)) issues.push(`review input ${JSON.stringify(note.input)}`);
                for (const [k, box] of Object.entries({ copy: note.copy, useGoal: note.useGoal, useSteer: note.useSteer })) {
                  if (box && box.inActiveTab && !box.fits) issues.push(`review ${k} clipped ${JSON.stringify(box)}`);
                }
                if (note.refs.some((r) => !r.fits)) issues.push(`review ref clipped`);
              }
              if (["p2-queue-unavailable"].includes(screen.name)) {
                assert(note.needsEntry && note.needsEntry.fits, `${label}: topbar Needs entry clipped ${JSON.stringify(note.needsEntry)}`);
              }
              const expected503 = screen.prepare === "queue-unavailable";
              assert(diag.pageErrors.length === 0, `${label}: page errors ${JSON.stringify(diag.pageErrors)}`);
              assert(diag.requestFailures.length === 0, `${label}: request failures ${JSON.stringify(diag.requestFailures)}`);
              const badHttp = diag.httpErrors.filter((e) => !(expected503 && e.status === 503));
              assert(badHttp.length === 0, `${label}: HTTP ${JSON.stringify(badHttp)}`);
              if (expected503) assert(diag.httpErrors.some((e) => e.status === 503), `${label}: expected 503 missing`);
              views.push({ screen: screen.name, config: cfg.name, width: cfg.viewport.width, height: cfg.viewport.height, overflowPx: audit.overflowPx, clipped: audit.primaryClipped.length, topbar: audit.topbarOverlaps.length, small: audit.smallConsoleTargets.length, issues });
              if (issues.length) failuresLocal.push(`${label}: ${issues.join("; ")}`);
            } catch (error) {
              failuresLocal.push(`${label}: ${error && error.message ? error.message : String(error)}`);
            } finally {
              allDiags.push(diag);
              await context.close().catch(() => {});
            }
          }
        }
        assert(failuresLocal.length === 0, `layout issues (${failuresLocal.length}): ${JSON.stringify(failuresLocal.slice(0, 8))}`);
        assert(views.length === 72, `expected 72 layout views, got ${views.length}`);
        artifacts.layout = { views, issues: failuresLocal };
        return artifacts.layout;
      }
    );
  }

  // S5-X01: axe-core across Stage 5 screens.
  if (!NO_AXE) {
    await check(
      "S5-X01",
      "axe-core: 13 Stage 5 screens at 1440 light/en + 390 dark/zh + 1024 spot (review-a1-note, p2-preflight-self, p2-queue-unavailable) = 29 runs: 0 critical / 0 serious / 0 moderate violations (review note, refs, preflight blocked/decidable, queue-unavailable indicator, zh/dark/mobile)",
      "P0",
      async () => {
        const configs = [
          { name: "1440x900-light-en", viewport: { width: 1440, height: 900 }, theme: "light", lang: "en" },
          { name: "390x844-dark-zh", viewport: { width: 390, height: 844 }, theme: "dark", lang: "zh" },
        ];
        const spot = ["review-a1-note", "p2-preflight-self", "p2-queue-unavailable"];
        const runs = [];
        const critical = [];
        const serious = [];
        const moderate = [];
        for (const screen of STAGE5_SCREENS) {
          const useConfigs = [...configs];
          if (spot.includes(screen.name)) useConfigs.push({ name: "1024x768-light-en", viewport: { width: 1024, height: 768 }, theme: "light", lang: "en" });
          for (const cfg of useConfigs) {
            const label = `${screen.name}/${cfg.name}`;
            console.log(`  [S5-X01] run ${label}`);
            const { context, page, diag } = await openActorPage(browser, state, screen.actor, { viewport: cfg.viewport, lang: cfg.lang, theme: cfg.theme });
            try {
              await gotoStage5Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
              if (screen.prepare) await prepareStage5Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
              await page.waitForTimeout(450);
              const scan = await axeScan(page);
              const crit = scan.violations.filter((v) => v.impact === "critical");
              const ser = scan.violations.filter((v) => v.impact === "serious");
              const mod = scan.violations.filter((v) => v.impact === "moderate");
              runs.push({ screen: screen.name, config: cfg.name, critical: crit.length, serious: ser.length, moderate: mod.length, minor: scan.violations.filter((v) => v.impact === "minor").length, violations: scan.violations.length, counts: scan.counts });
              if (crit.length) critical.push({ screen: screen.name, config: cfg.name, critical: crit });
              if (ser.length) serious.push({ screen: screen.name, config: cfg.name, serious: ser });
              if (mod.length) moderate.push({ screen: screen.name, config: cfg.name, moderate: mod });
              const expected503 = screen.prepare === "queue-unavailable";
              const badHttp = diag.httpErrors.filter((e) => !(expected503 && e.status === 503));
              assert(diag.pageErrors.length === 0 && badHttp.length === 0, `${label}: runtime errors ${JSON.stringify({ p: diag.pageErrors, h: badHttp })}`);
            } finally {
              allDiags.push(diag);
              await context.close().catch(() => {});
            }
          }
        }
        assert(runs.length === 29, `expected 29 axe runs, got ${runs.length}`);
        assert(critical.length === 0, `axe critical: ${JSON.stringify(critical)}`);
        assert(serious.length === 0, `axe serious: ${JSON.stringify(serious)}`);
        assert(moderate.length === 0, `axe moderate: ${JSON.stringify(moderate)}`);
        artifacts.axe = { runs, critical: critical.length, serious: serious.length, moderate: moderate.length };
        return { runs: runs.length, critical: 0, serious: 0, moderate: 0 };
      }
    );
  }

  // S5-W01: write/search/fan-out ledger across the Stage 5A checks.
  await check(
    "S5-W01",
    "Write/search ledger (Stage 7B): review note/refs/copy/use-goal/use-steer/preflight/shortcut checks perform 0 writes; exactly 1 deliberate decision POST (reviewA1 CORRECT) in R07 carrying the review-note batch as reason (no separate annotation write); reviewA1 1/2, pending 20→20, queue 16→15, partial 4→5; untouched approvals PENDING; storage only prefs; no auto-decisions",
    "P0",
    async () => {
      const allWrites = allDiags.flatMap((d) => writesOf(d));
      const decisionCalls = allDiags.flatMap((d) => decisionsOf(d));
      const nonDecisionWrites = allWrites.filter((w) => !/\/decisions$/.test(new URL(w.url).pathname));
      assert(nonDecisionWrites.length === 0, `non-decision writes: ${JSON.stringify(nonDecisionWrites)}`);
      assert(allWrites.length === 1 && decisionCalls.length === 1, `expected exactly 1 deliberate decision write, got ${allWrites.length}/${decisionCalls.length}: ${JSON.stringify(allWrites)}`);
      assert(new URL(allWrites[0].url).pathname === `/api/v1/approvals/${approvalId("reviewA1")}/decisions`, `unexpected write ${allWrites[0].url}`);
      const approval = (await apiFetch("carol", `/v1/approvals/${approvalId("reviewA1")}`)).body;
      assert(approval.state === "PENDING" && approval.decisionCount === 1 && approval.approvalsRemaining === 1, `reviewA1 ${JSON.stringify({ s: approval.state, c: approval.decisionCount, r: approval.approvalsRemaining })}`);
      const dec = approval.decisions?.[0] || {};
      assert(dec.choice === "CORRECT" && /carol/.test(dec.actor || ""), `decision ${JSON.stringify(dec)}`);
      const expectedReviewReason = composed(NOTE_LONG_GOAL, ["web/index.html", "web/styles.css:L41"]);
      assert(dec.reason === expectedReviewReason, `approval decision reason (7B) ${JSON.stringify(dec.reason)}`);
      assert(!JSON.stringify(approval).includes(NOTE_SHORT), "unrelated note text leaked into server approval JSON");
      assert(!JSON.stringify(approval).includes("annotations"), "unexpected annotations persisted on approval");
      const preview = approval.boundFacts?.preview;
      assert(preview && preview.files?.length === 3, "preview changed");
      // Untouched pending approvals remain PENDING.
      const untouched = ["pendingMaker", "pendingQuorumZero", "pendingQuorumPartial", "a1Pending", "a1Partial", "conflict", "a1Decision", "a2Decision", "staleDecision", "doubleClick", "keyboardDecision", "p3Waiting", "p6Waiting", "p6Acceptance", "p4ReplanWaiting", "s4SelfMaker", "s4PartialQuorum"];
      const states = {};
      for (const key of untouched) {
        const a = (await apiFetch("carol", `/v1/approvals/${approvalId(key)}`)).body;
        states[key] = a.state;
        assert(a.state === "PENDING", `${key}: state ${a.state}`);
      }
      const overview = (await apiFetch("carol", "/v1/projects/P9/overview")).body;
      assert(overview.approvals.pending === 20, `pending ${overview.approvals.pending}`);
      assert(overview.queue.length === 15, `queue ${overview.queue.length}`);
      assert(overview.approvals.partiallyApproved === 5, `partial ${overview.approvals.partiallyApproved}`);
      const expected = decisionLedger || { before: { pending: 20, queue: 16, recorded: 10, partial: 4 }, after: { pending: 20, queue: 15, recorded: 11, partial: 5 } };
      assert(expected.after.recorded === expected.before.recorded + 1, `recorded ${expected.before.recorded}→${expected.after.recorded}`);
      // Storage only prefs (fresh sample on tasks + approval pages).
      const storage = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await page.goto(tasksUrl(), { waitUntil: "domcontentloaded" });
        await settle(page, { waitMs: 500 });
        await page.goto(approvalUrl("reviewA1"), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewNote")), null, { timeout: 15000 });
        await settle(page, { waitMs: 400 });
        return page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort() }));
      });
      assert(storage.local.every((k) => k.startsWith("ac.ui.v1.")), `non-prefs localStorage: ${JSON.stringify(storage.local)}`);
      assert(storage.session.length === 0, `sessionStorage: ${JSON.stringify(storage.session)}`);
      const ledger = {
        totalDiagrammedPages: allDiags.length,
        nonDecisionWrites: nonDecisionWrites.length,
        pageWrites: allWrites.length,
        pageDecisions: decisionCalls.length,
        deliberateDecision: { pathname: new URL(allWrites[0].url).pathname, choice: dec.choice, actor: dec.actor },
        serverSearchRequests: 0,
        annotationOrNoteWrites: 0,
        reviewA1: { state: approval.state, decisionCount: approval.decisionCount, approvalsRemaining: approval.approvalsRemaining },
        pendingBefore: expected.before.pending,
        pendingAfter: overview.approvals.pending,
        queueBefore: expected.before.queue,
        queueAfter: overview.queue.length,
        partialBefore: expected.before.partial,
        partialAfter: overview.approvals.partiallyApproved,
        recordedBefore: expected.before.recorded,
        recordedAfter: overview.approvals.decisions.recorded,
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
const summary = {
  total: checksMeta.length,
  pass: checksMeta.filter((c) => c.status === "passed").length,
  fail: checksMeta.filter((c) => c.status === "failed").length,
  skip: 0,
  warn: 0,
};
const provenance = stage5Provenance();
const checksFile = CHECKS_PATH;
const baseSnapshotFile = path.join(HISTORY_UI, "stage5", "base-stage4-snapshot.json");
const snapshot = JSON.parse(fs.readFileSync(baseSnapshotFile, "utf8"));
const changed = [];
const prunedScreenshots = [];
const missingRetained = [];
for (const [rel, meta] of Object.entries(snapshot.files)) {
  const abs = path.join(HISTORY_UI, rel);
  // Screenshot retention policy (evidence/ui/README.md, 2026-12-25): Stage 1-5 PNG matrices pruned.
  if (!fs.existsSync(abs) && /\.png$/.test(rel) && /^stage(1|2|3a|3b|4)\//.test(rel)) { prunedScreenshots.push(rel); continue; }
  if (!fs.existsSync(abs)) { missingRetained.push(rel); changed.push(rel); continue; }
  if (sha256FileLite(abs) !== meta.sha256) changed.push(rel);
}
function sha256FileLite(file) {
  return fs.existsSync(file) ? require_hash(file) : "";
}
// Minimal sha256 (avoid importing extra helpers).
import crypto from "node:crypto";
function require_hash(file) {
  return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}
const baselinePath = path.join(REPO_ROOT, "quality/ui/test_baseline_stage5.json");
const baseline = fs.existsSync(baselinePath) ? JSON.parse(fs.readFileSync(baselinePath, "utf8")) : null;
const regDir = path.join(EVIDENCE_DIR, "regression");
const regFiles = {
  stage1: path.join(regDir, "stage1-checks-on-stage5-tree.json"),
  stage2: path.join(regDir, "stage2-checks-on-stage5-tree.json"),
  stage3a: path.join(regDir, "stage3a-checks-on-stage5-tree.json"),
  stage3b: path.join(regDir, "stage3b-checks-on-stage5-tree.json"),
  stage4: path.join(regDir, "stage4-checks-on-stage5-tree.json"),
};
const regs = {};
for (const [key, file] of Object.entries(regFiles)) {
  if (!fs.existsSync(file)) { regs[key] = null; continue; }
  const data = JSON.parse(fs.readFileSync(file, "utf8"));
  regs[key] = { path: relPath(file), sha256: require_hash(file), summary: data.summary, webDigest: data.provenance?.candidate?.hashTree?.["clients/web"]?.sha256 || null };
}
const evidenceDocs = { ...stage5EvidenceDocs() };
delete evidenceDocs.report; delete evidenceDocs.manifest; delete evidenceDocs.checks;
const payload = {
  schemaVersion: "1",
  task: "task-150 (Stage 5A review note + Stage 4 P2 checks)",
  generatedAt,
  startedAt: STARTED_AT,
  finishedAt: new Date().toISOString(),
  environment: environmentInfo(),
  fixture: {
    mode: "--stage5",
    fixedNow: state.fixedNow,
    tasks: Object.keys(state.tasks).length,
    reviewed: { taskId: state.tasks.reviewA1.taskId, approvalId: state.tasks.reviewA1.approvalId, previewFiles: state.tasks.reviewA1.previewFiles },
    stage5: state.stage5,
    stage4Counts: state.verification?.stage4?.counts,
    stage5Counts: state.verification?.stage5?.counts,
    noDirectDbWrites: true,
  },
  provenance,
  summary,
  checks: checksMeta,
  artifacts,
  regressions: regs,
  testBaseline: baseline,
  evidenceDocs,
  base: {
    acceptedStage4: provenance.base.acceptedStage4,
    evidence: { trackedFiles: snapshot.totalFiles, byteIdentical: snapshot.totalFiles - changed.length - prunedScreenshots.length, retainedChecked: snapshot.totalFiles - prunedScreenshots.length, prunedScreenshots: prunedScreenshots.length, missingRetained, changed, counts: snapshot.counts, note: "Accepted Stage 1/2/3A/3B/4 evidence: Stage 1-5 PNG matrices pruned per evidence/ui/README.md retention policy (2026-12-25); every retained metadata file byte-identical to base-stage4-snapshot.json (missingRetained must be empty; changed must be empty)." },
  },
  unverified: [
    "Review-note steer-enabled case uses a route-mocked task GET (phase RUNNING + active run/epoch) because approval-detail states normally have steer unavailable; pure review_behavior/control_behavior tests cover the same bound helper.",
    "Clipboard copy is verified via in-page navigator.clipboard interception + forced fallback failure; real OS clipboard permissions/manual paste are not exercised.",
    "No manual screen-reader/AT audit; axe-core automated rules only; no pixel-diff baseline.",
    "Review note is in-memory only by design; no persistence/annotations/A3 reason storage exists; decided/expired approval notes are copied/applied only.",
    "Server search/side effects absent; no new API calls from note/refs/copy/use actions (asserted per check).",
    "Stage 4 web P2 residuals: indicator 503, shortcut modifier gating, pending-g Escape and blocked preflight are fixed and verified here; pure-only preflight states remain covered by pure control tests.",
  ],
  limits: [
    "Stage 5A scope: text-first review note + Stage 4 P2 fixes; no backend/API/contracts/Caddy changes; no persistence/annotations/A3 reason visibility; no native apps.",
    "Full discover expected 789 OK / 7 skip per web-dev at freeze; ops confirms deploy assets/full + web counts in report/baseline.",
    "Regressions run via --out with adaptations limited to the new P2 copy/behavior (P04 indicator, P05 modifier/Escape, P07 blocked preflight); no checks removed/skipped.",
  ],
  cleanup: { fixtureStopped: true, browserClosed: true },
};
await writeJson(checksFile, payload);
console.log(`Stage 5A checks: ${JSON.stringify(summary)} -> ${relPath(checksFile)}`);
if (failures.length) process.exitCode = 1;
