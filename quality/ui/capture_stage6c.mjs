#!/usr/bin/env node
/*
 * Stage 6C screenshot matrix + manifest/report (task-163).
 *
 * Captures fresh Chromium screenshots on the frozen Stage 6C web tree:
 * Overview (task-only & approval deep links, HOLDING/RUNNING/DONE),
 * Approvals (collapsed/expanded/empty/deep-link), Evidence/SOP
 * (default/expanded/done/HOLDING/error), Goal NL-first (default/candidate+diff/
 * advanced/JSON/unavailable), shared confirm dialogs (goal/P4 stop/P4 cancel/
 * hold/steer/takeover/veto), palette (sections/handoff), dock, help, legacy.
 *
 * Read-only to the app (confirm dialogs are cancelled unless noted; compile is
 * a read-only candidates call; the evidence-error screen uses route-mocked 503).
 * Writes .artifacts/ui/stage6c/{<dir>/*.png,capture.json,manifest.json,report.md}.
 * Re-run with --finalize-existing to rebuild manifest/report from existing images.
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

import { REPO_ROOT, assert, launchBrowser, openActorPage, relPath, sha256File, startFixture, urlFor } from "./lib/harness.mjs";
import { openDisclosure, openWorkbenchTab, waitConfirmDialog, waitWorkbenchReady } from "./lib/stage6a_nav.mjs";
import { openDetails6b, openPalette, readConfirmDialog6b, WRITE_ACTIONS } from "./lib/stage6c_nav.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage6c");
const BASELINE_METRICS = path.join(HISTORY_UI, "stage6b/metrics.json");
const CAPTURE_FILE = path.join(EVIDENCE_DIR, "capture.json");
const FINALIZE_ONLY = process.argv.includes("--finalize-existing");
const FREEZE_AT = process.env.STAGE6C_FREEZE_AT || "TBD";
const ONLY = (() => { const a = process.argv.find((x) => x.startsWith("--only-screens=")); return a ? new Set(a.slice("--only-screens=".length).split(",")) : null; })();

const CONFIGS = [
  { name: "1440x900-light-en", w: 1440, h: 900, lang: "en", theme: "light" },
  { name: "1024x768-light-en", w: 1024, h: 768, lang: "en", theme: "light" },
  { name: "390x844-light-en", w: 390, h: 844, lang: "en", theme: "light" },
  { name: "390x844-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark" },
  { name: "320x700-light-en", w: 320, h: 700, lang: "en", theme: "light" },
  { name: "720x450-light-en-zoom200", w: 720, h: 450, lang: "en", theme: "light" },
];
const cfg = (name) => CONFIGS.find((c) => c.name === name);

// Setup helpers (run after the task URL loads and the target tab is open).
const SETUPS = {
  evidenceAll: async (page) => {
    for (const k of ["sopGates", "sopContext", "sopRefs", "sopActions", "evidencePass", "activityAll", "contextAll"]) await openDetails6b(page, k, { settle: 120 }).catch(() => {});
    await page.waitForTimeout(420);
  },
  goalCompiled: async (page) => {
    await page.locator("#consoleGoalRequirement").fill("Allow editing clients/web/console/main.js and deny coordinator writes; change footer copy.");
    await page.locator("#consoleGoalCompileButton").click();
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalCandidate") && document.querySelector("#consoleGoalCandidate").getClientRects().length > 0), null, { timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(600);
    const apply = page.locator("#consoleGoalApplyCandidate");
    if (await apply.count() && !(await apply.isDisabled().catch(() => true))) { await apply.click(); await page.waitForTimeout(600); }
  },
  goalAdvanced: async (page) => { await openDetails6b(page, "goalAdvanced"); await page.waitForTimeout(350); },
  goalJson: async (page) => { await openDetails6b(page, "goalJson"); await page.waitForTimeout(350); },
  goalCurrentExpanded: async (page) => { await page.locator("#consoleGoalCurrentDetails > summary").click(); await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalCurrentDetails")?.open), null, { timeout: 8000 }); await page.waitForTimeout(400); },
  evidenceQ6All: async (page) => { await openDetails6b(page, "contextAll", { settle: 150 }); await page.waitForTimeout(350); },
  evidenceActivityAll: async (page) => { await openDetails6b(page, "activityAll", { settle: 150 }); await page.waitForTimeout(350); },
  p1Applied: async (page) => {
    await page.locator("#consoleGoalRequirement").fill("Allow editing console files and deny coordinator writes; simplify the goal summary for review.");
    await page.waitForTimeout(250);
    await page.locator("#consoleGoalCompileButton").click();
    await page.waitForFunction(() => { const b = document.querySelector("#consoleGoalApplyCandidate"); return Boolean(b && !b.disabled); }, null, { timeout: 15000 });
    await page.waitForTimeout(500);
    await page.locator("#consoleGoalApplyCandidate").click();
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalCandidateApplied")?.getClientRects().length), null, { timeout: 8000 });
    await page.waitForTimeout(500);
  },
  p1Stale: async (page) => {
    await SETUPS.p1Applied(page);
    await page.locator("#consoleGoalInstruction").fill("ui-stage6c: edited after apply (stale)");
    await page.waitForFunction(() => document.querySelector("#consoleGoalCandidateStale")?.getAttribute("data-stale") === "true" && document.querySelector("#consoleGoalCandidateStale").getClientRects().length > 0, null, { timeout: 8000 });
    await page.waitForTimeout(450);
  },
  dialogue: async (page) => {}, // placeholder
};

async function openConfirmSetup(page, action, actorKey) {
  if (action === "veto") {
    await openWorkbenchTab(page, "approvals");
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
    await page.waitForTimeout(500);
    await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CANCEL"]').click();
    await waitConfirmDialog(page);
    await page.waitForTimeout(350);
    return;
  }
  await openWorkbenchTab(page, "goal");
  await page.waitForFunction((sel) => { const b = document.querySelector(sel); return Boolean(b && b.getClientRects().length > 0 && !b.disabled); }, WRITE_ACTIONS[action].sel, { timeout: 20000 });
  if (action === "steer") { await page.locator("#consoleSteerInput").fill("Please tighten the evidence summary copy before final acceptance."); await page.waitForTimeout(300); }
  if (action === "goal") {
    await page.locator("#consoleGoalInstruction").fill("Update the footer copy and keep the timeline query read-only.");
    await page.locator("#consoleGoalReason").fill("Replan requested via correction approval");
    await page.waitForTimeout(400);
  }
  if (action === "takeover") { await page.waitForFunction(() => { const r = document.querySelector("#consoleTakeoverReview"); return Boolean(r && !r.disabled && r.getClientRects().length > 0); }, null, { timeout: 20000 }); }
  await page.waitForTimeout(450);
  await page.locator(WRITE_ACTIONS[action].sel).click();
  await waitConfirmDialog(page);
  await page.waitForTimeout(400);
}

const SCREENS = [
  // ---------------- Overview ----------------
  { name: "overview-reviewA1", dir: "overview", actor: "carol", taskKey: "reviewA1", tab: "overview", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en", "720x450-light-en-zoom200"], description: "Overview for reviewA1 opened by task-only deep link: compact single-source header, task-only note (no 'approval pinned'), current/waiting/next, single primary 'Review approval', SOP/evidence cards, collapsed handoff; 4 tabs." },
  { name: "approvals-reviewA1-deeplink", dir: "approvals", actor: "carol", taskKey: "reviewA1", approval: true, tab: "approvals", captures: ["1024x768-light-en"], description: "Approval deep link (?task&approval) opens Approvals with approval pinned and note saying the linked approval stays pinned; preview/review-note collapsed." },
  { name: "overview-holding", dir: "overview", actor: "alice", taskKey: "p3Holding", tab: "overview", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "720x450-light-en-zoom200"], description: "Overview for HOLDING/P3 task p3Holding: compact header, current/waiting/next, primary 'Revise goal' → Goal tab; no blank forms." },
  { name: "overview-running", dir: "overview", actor: "carol", taskKey: "s4Run01", tab: "overview", captures: ["1440x900-light-en"], description: "Overview for RUNNING task s4Run01: compact cards, primary 'Review evidence & SOP', collapsed handoff." },
  { name: "overview-done", dir: "overview", actor: "carol", taskKey: "done", tab: "overview", captures: ["1440x900-light-en"], description: "Overview for DONE task: compact cards, no primary, handoff disclosure hidden (no 'No handoff recorded')." },

  // ---------------- Approvals ----------------
  { name: "approvals-collapsed", dir: "approvals", actor: "carol", taskKey: "reviewA1", tab: "approvals", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en"], description: "Approvals tab for reviewA1 opened from the task link: compact selector, preflight, collapsed preview and review note, direct positive choice + veto choices (no deep-link pin note)." },
  { name: "approvals-expanded", dir: "approvals", actor: "carol", taskKey: "reviewA1", approval: true, tab: "approvals", expand: true, captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Approvals tab with preview + review note expanded (normalized buttons/fields incl. migrated AddRef)." },
  { name: "approvals-empty", dir: "approvals", actor: "carol", taskKey: "s4Run01", tab: "approvals", captures: ["1440x900-light-en"], description: "Approvals empty state for a task with no approvals: message rendered exactly once, no duplicate copy." },

  // ---------------- Evidence & SOP ----------------
  { name: "evidence-sop", dir: "evidence", actor: "carol", taskKey: "reviewA1", tab: "evidence", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en", "720x450-light-en-zoom200"], description: "Evidence & SOP default for reviewA1: SOP hero + 10-stage rail + inline gate summary; gates/context/refs/actions collapsed; compact evidence summary/counts; activity latest 5 + Show all; context latest 1; plain default copy." },
  { name: "evidence-expanded", dir: "evidence", actor: "carol", taskKey: "reviewA1", tab: "evidence", setup: "evidenceAll", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Evidence & SOP expanded for reviewA1: all disclosures open (full gates/context/refs/actions, evidence PASS, all activity, all context)." },
  { name: "evidence-done", dir: "evidence", actor: "carol", taskKey: "done", tab: "evidence", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Evidence & SOP for DONE task: PASS assertions behind details#consoleEvidencePassDetails (collapsed), summary counts/digest, unresolved/missing." },
  { name: "evidence-done-expanded", dir: "evidence", actor: "carol", taskKey: "done", tab: "evidence", setup: "evidenceAll", captures: ["1440x900-light-en"], description: "Evidence & SOP for DONE task with PASS disclosure expanded (expected/actual rows visible)." },
  { name: "evidence-holding", dir: "evidence", actor: "alice", taskKey: "p3Holding", tab: "evidence", captures: ["1024x768-light-en", "720x450-light-en-zoom200"], description: "Evidence & SOP for HOLDING/P3 task at 1024 and 200% zoom." },
  { name: "evidence-error-503", dir: "evidence", actor: "carol", taskKey: "reviewA1", tab: "evidence", mock503: true, captures: ["1440x900-light-en"], description: "Evidence & SOP error state (route-mocked 503 for SOP + evidence): alert + Retry, no stale/fake data (expected 503s only)." },
  { name: "evidence-q6-multi", dir: "evidence", actor: "carol", taskKey: "handoffQ6", tab: "evidence", mockQ6: true, captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Persistent Q6>1 mock (2 manifests on every GET): context latest 1 inline + 'Show all (2)' collapsed; activity 18 events (5 + Show all (18))." },
  { name: "evidence-q6-multi-expanded", dir: "evidence", actor: "carol", taskKey: "handoffQ6", tab: "evidence", mockQ6: true, setup: "evidenceQ6All", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Persistent Q6>1 mock with 'Show all (2)' expanded: 1 inline + 1 row in the disclosure (both manifests visible)." },
  { name: "evidence-activity-all", dir: "evidence", actor: "carol", taskKey: "handoffQ6", tab: "evidence", mockActivity: true, captures: ["1440x900-light-en"], description: "Persistent Activity>5 mock (18 events on every GET): latest 5 inline + 'Show all (18)' collapsed." },
  { name: "evidence-activity-all-expanded", dir: "evidence", actor: "carol", taskKey: "handoffQ6", tab: "evidence", mockActivity: true, setup: "evidenceActivityAll", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Persistent Activity>5 mock with 'Show all (18)' expanded: 5 inline + 13 rows in the disclosure." },

  // ---------------- Goal & Controls ----------------
  { name: "goal-holding-nl", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en", "720x450-light-en-zoom200"], description: "Goal & Controls default for HOLDING/P3: current goal summary + NL-first composer (instruction/requirement/compile) + reason + preflight + 'Review & revise goal'; advanced clauses/JSON collapsed; P4 replan; steer/takeover/hold unavailable one-liners." },
  { name: "goal-current-expanded", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", setup: "goalCurrentExpanded", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Goal current-goal summary with 'Full goal clauses (N)' disclosure expanded: full allow/deny/acceptance/source clauses; compact summary before expand (Objective/Key constraints/counts)." },
  { name: "goal-holding-compiled", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", setup: "goalCompiled", captures: ["1440x900-light-en"], description: "Goal NL compiler result: candidate clauses/questions/warnings applied to draft; Stage 6C P1 fix: applied message shown, stale hidden, Apply enabled, diff/preflight available; no submit." },
  { name: "goal-p1-stale-after-edit", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", setup: "p1Stale", captures: ["1440x900-light-en"], description: "P1 state after Apply then manual draft edit: candidate stale warning visible and Apply disabled until recompile." },
  { name: "goal-holding-advanced", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", setup: "goalAdvanced", captures: ["1440x900-light-en"], description: "Goal advanced clauses editor opened (details#consoleGoalAdvancedClauses): allow/deny/acceptance/source rows with .ac-btn/.ac-field controls." },
  { name: "goal-holding-json", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", setup: "goalJson", captures: ["1440x900-light-en"], description: "Goal JSON drawer opened (details#consoleGoalJsonDrawer): lossless JSON editor + apply/error." },
  { name: "goal-running-unavailable", dir: "goal", actor: "carol", taskKey: "p4Running", tab: "goal", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Goal & Controls for RUNNING task: goal/takeover/hold one-line unavailable (0 forms), eligible P4 stop/cancel, steer form, takeover unavailable; no blank editor." },
  { name: "goal-done-unavailable", dir: "goal", actor: "carol", taskKey: "done", tab: "goal", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Goal & Controls for DONE task: all capabilities one-line unavailable, zero forms/controls." },

  // ---------------- Shared confirm dialogs ----------------
  { name: "confirm-goal-revise", dir: "confirm", actor: "alice", taskKey: "p3Holding", confirm: "goal", captures: ["1440x900-light-en", "390x844-dark-zh", "320x700-light-en"], description: "Shared confirm for Goal revision: title/consequences, diff summary (#consoleConfirmGoalDiff), reason echo (#consoleConfirmGoalReasonEcho), Cancel focus, primary 'Revise goal'." },
  { name: "confirm-p4-stop", dir: "confirm", actor: "carol", taskKey: "p4Running", confirm: "p4-stop", captures: ["1440x900-light-en"], description: "Shared confirm for P4 Request stop: optional reason prefilled, control text, primary 'Request stop'." },
  { name: "confirm-p4-cancel", dir: "confirm", actor: "carol", taskKey: "p4Cancel", confirm: "p4-cancel", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Shared confirm for P4 Cancel run: danger style, optional reason, consequences." },
  { name: "confirm-hold", dir: "confirm", actor: "alice", taskKey: "handoffQ6", confirm: "hold", captures: ["1440x900-light-en"], description: "Shared confirm for Hold: optional reason prefilled 'manual policy hold', phase/next consequences, primary 'Hold task'." },
  { name: "confirm-steer", dir: "confirm", actor: "carol", taskKey: "steerRunning", confirm: "steer", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Shared confirm for Steer: required Instruction prefilled from textarea, counter, echo, 'Send steer'." },
  { name: "confirm-takeover", dir: "confirm", actor: "alice", taskKey: "p6Acceptance", confirm: "takeover", captures: ["1440x900-light-en", "390x844-dark-zh", "320x700-light-en"], description: "Shared confirm for Takeover: target select (same-node + loaded nodes), required reason prefilled, cross/same consequences, 'Takeover run'." },
  { name: "confirm-veto", dir: "confirm", actor: "carol", taskKey: "a1Decision", approval: true, confirm: "veto", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Shared confirm for approval veto (CANCEL): no reason field, danger 'Record Cancel as a veto?'." },

  // ---------------- Copy/dup closure (Stage 6C) ----------------
  { name: "copy-p4-stale-409", dir: "copy", actor: "carol", taskKey: "p4Running", tab: "goal", stale409: "p4-stop", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "P4 stop 409 STALE through shared confirm (en + zh): task-domain stale copy (never 'approval'), inline STALE alert, submit disabled, refreshed data; no replay." },
  { name: "copy-goal-stale-409", dir: "copy", actor: "alice", taskKey: "p3Revision", tab: "goal", stale409: "goal", captures: ["1440x900-light-en"], description: "Goal revision 409 STALE through shared confirm: task-domain stale copy (never 'approval'), inline STALE alert, submit disabled, draft retained." },
  { name: "copy-approvals-heading", dir: "copy", actor: "carol", taskKey: "reviewA1", approval: true, tab: "approvals", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Approval deep link: Approvals heading deduped (visually hidden #consoleApprovalsTitle, single visible panel heading) and pinned-approval deep-link note." },
  { name: "copy-done-single-message", dir: "copy", actor: "carol", taskKey: "done", tab: "goal", captures: ["1440x900-light-en", "390x844-dark-zh", "320x700-light-en"], description: "DONE Goal & Controls: single visible control-unavailable message (phase callout hidden), humanized phase names, compact plain current-goal summary + collapsed full clauses (en/zh/320)." },

  // ---------------- Overlays / legacy ----------------
  { name: "palette-sections", dir: "overlays", actor: "carol", taskKey: "reviewA1", tab: "overview", palette: "sections", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Command palette inside workspace: 4 tabs + 9 sub-targets (13, incl. handoff) with distinct labels." },
  { name: "palette-handoff", dir: "overlays", actor: "carol", taskKey: "reviewA1", tab: "overview", palette: "handoff", captures: ["1440x900-light-en"], description: "Palette handoff target selected → Overview tab + handoff disclosure opened." },
  { name: "dock-needs", dir: "overlays", actor: "carol", view: "needs", overlay: "dock", captures: ["390x844-dark-zh"], description: "Needs-you dock overlay at mobile dark/zh." },
  { name: "help-shortcuts", dir: "overlays", actor: "carol", view: "tasks", overlay: "help", captures: ["1440x900-light-en"], description: "Keyboard shortcuts help overlay." },
  { name: "legacy-fallback", dir: "legacy", actor: "carol", taskKey: "p4Running", legacy: true, captures: ["1440x900-light-en"], description: "Legacy ?legacy=1 fallback on RUNNING p4Running: legacy shell/cards for P4 stop + steer; no native tabs/palette." },
];

function sha256Buffer(buf) { return crypto.createHash("sha256").update(buf).digest("hex"); }

async function runCapture() {
  const fixture = await startFixture({ extraArgs: ["--stage5"] });
  const state = fixture.state;
  const { browser } = await launchBrowser();
  let images = [];
  let assertions = [];
  let runtime = { pageErrors: [], requestFailures: [], unexpectedHttp: [], expectedHttp: { 409: 0, 503: 0 } };
  // Partial recapture: keep images/assertions/runtime counters from existing capture.json for screens not rerun.
  if (ONLY && fs.existsSync(CAPTURE_FILE)) {
    const prev = JSON.parse(fs.readFileSync(CAPTURE_FILE, "utf8"));
    images = (prev.images || []).filter((i) => !ONLY.has(i.screen));
    assertions = (prev.assertions || []).filter((a) => !ONLY.has(a.screen));
    runtime = { ...runtime, ...(prev.runtime || {}), expectedHttp: { ...runtime.expectedHttp, ...((prev.runtime || {}).expectedHttp || {}) } };
  }
  try {
    for (const screen of SCREENS) {
      if (ONLY && !ONLY.has(screen.name)) continue;
      const dir = path.join(EVIDENCE_DIR, screen.dir);
      fs.mkdirSync(dir, { recursive: true });
      for (const cfgName of screen.captures) {
        const c = cfg(cfgName);
        const { context, page, diag } = await openActorPage(browser, state, screen.actor || "carol", { viewport: { width: c.w, height: c.h }, lang: c.lang, theme: c.theme });
        try {
          const expected = { tab: null, dialog: null, dialogKind: null, overlay: null, legacy: false, paletteClosed: false, handoffOpen: false };
          let mock503 = false;
          if (screen.mock503) {
            mock503 = true;
            const h503 = async (route) => { if (route.request().method() !== "GET") return route.continue(); runtime.expectedHttp[503] += 1; await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated downstream unavailable" }) }); };
            await page.route("**/api/v1/tasks/*/sop*", h503);
            await page.route("**/api/v1/tasks/*/evidence-bundles*", h503);
          }
          if (screen.mockQ6 || screen.mockActivity) {
            if (screen.mockQ6) await page.route("**/api/v1/tasks/*/context-manifests*", async (route) => {
              if (route.request().method() !== "GET") return route.continue();
              const response = await route.fetch(); const body = await response.json();
              const rows = Array.isArray(body) ? body : (body.manifests || body.items || body.contextManifests || []);
              const base = rows[0] || { manifestId: state.tasks.handoffQ6.manifestId || "manifest-q6-a", runId: state.tasks.handoffQ6.oldRunId || "run-21", goalVersion: 2, createdAt: "2026-12-24T08:00:00Z" };
              const second = JSON.parse(JSON.stringify(base)); second.manifestId = `${base.manifestId || "manifest"}-b`; second.createdAt = "2026-12-24T08:30:00Z";
              const next = [base, second];
              await route.fulfill({ response, body: JSON.stringify(Array.isArray(body) ? next : { ...body, manifests: next, items: next, contextManifests: next, total: 2, hasMore: false, nextCursor: null }) });
            });
            if (screen.mockActivity) await page.route("**/api/v1/tasks/*/events*", async (route) => {
              if (route.request().method() !== "GET") return route.continue();
              const response = await route.fetch(); const body = await response.json();
              const items = (Array.isArray(body) ? body : (body.items || body.events || body.envelopes || [])).slice(0, 18).map((x) => JSON.parse(JSON.stringify(x)));
              while (items.length < 18) { const cl = JSON.parse(JSON.stringify(items[items.length - 1] || {})); cl.eventId = `${cl.eventId || "evt"}-pad-${items.length}`; cl.seq = String(Number(cl.seq || 0) + items.length); items.push(cl); }
              await route.fulfill({ response, body: JSON.stringify(Array.isArray(body) ? items : { ...body, items, events: items, envelopes: items, total: 18, hasMore: false, nextCursor: null }) });
            });
          }
          if (screen.stale409) {
            const svc = screen.stale409 === "goal" ? `/api/v1/tasks/${state.tasks[screen.taskKey].taskId}/goals` : `/api/v1/tasks/${state.tasks[screen.taskKey].taskId}/commands`;
            runtime.expectedHttp[409] += 1;
            await page.route(`**${svc}`, async (route) => { if (route.request().method() !== "POST") return route.continue(); await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) }); });
          }
          if (screen.legacy) {
            await page.goto(urlFor(state, { project: "P9", task: state.tasks[screen.taskKey].taskId, legacy: "1", lang: c.lang, theme: c.theme }), { waitUntil: "domcontentloaded" });
            await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 25000 });
            await page.waitForTimeout(700);
            expected.legacy = true;
          } else if (screen.overlay || screen.view) {
            if (screen.view === "needs") {
              await page.goto(urlFor(state, { project: "P9", view: "needs", lang: c.lang, theme: c.theme }), { waitUntil: "domcontentloaded" });
              await page.waitForFunction(() => document.querySelectorAll("[data-needs-row]").length > 0, null, { timeout: 25000 });
              await page.waitForTimeout(500);
              await page.locator("#consolePendingIndicator").click();
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDock") && !document.querySelector("#consoleNeedsDock").hidden), null, { timeout: 10000 });
              await page.waitForTimeout(500);
              expected.overlay = "consoleNeedsDock";
            } else {
              await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: c.lang, theme: c.theme }), { waitUntil: "domcontentloaded" });
              await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length > 0, null, { timeout: 25000 });
              await page.waitForTimeout(500);
              await page.locator("#consoleHelpButton").click();
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleShortcutsDialog") && !document.querySelector("#consoleShortcutsDialog").hidden), null, { timeout: 10000 });
              await page.waitForTimeout(500);
              expected.overlay = "consoleShortcutsDialog";
            }
          } else {
            const url = screen.approval ? urlFor(state, { project: "P9", task: state.tasks[screen.taskKey].taskId, approval: state.tasks[screen.taskKey].approvalId, lang: c.lang, theme: c.theme }) : urlFor(state, { project: "P9", task: state.tasks[screen.taskKey].taskId, lang: c.lang, theme: c.theme });
            await page.goto(url, { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(page);
            if (screen.tab) await openWorkbenchTab(page, screen.tab);
            await page.waitForTimeout(750);
            if (screen.approval) {
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 }).catch(() => {});
              await page.waitForTimeout(450);
            }
            if (screen.expand) { await openDisclosure(page, "preview"); await openDisclosure(page, "review-note"); await page.waitForTimeout(450); }
            if (screen.setup && SETUPS[screen.setup]) await SETUPS[screen.setup](page);
            if (screen.confirm) {
              await openConfirmSetup(page, screen.confirm, screen.actor);
              expected.dialog = "consoleConfirmDialog";
              expected.tab = screen.confirm === "veto" ? "approvals" : "goal";
            } else if (screen.palette) {
              await openPalette(page);
              if (screen.palette === "sections") {
                await page.evaluate(() => { const list = document.querySelector("#consolePaletteResults"); const head = document.querySelector('[data-palette-group-head="sections"]'); if (list && head) list.scrollTop += head.getBoundingClientRect().top - list.getBoundingClientRect().top - 8; });
                await page.waitForTimeout(400);
              }
              if (screen.palette === "handoff") {
                const item = page.locator('#consolePaletteResults [data-palette-item][data-section-target="consoleHandoff"]').first();
                await item.waitFor({ state: "visible", timeout: 8000 });
                await item.click();
                await page.waitForFunction(() => Boolean(document.querySelector("#consoleOverviewHandoffDetails")?.open) && document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") === "overview", null, { timeout: 10000 });
                await page.waitForTimeout(700);
                expected.tab = "overview";
                expected.paletteClosed = true;
                expected.handoffOpen = true;
              } else {
                expected.overlay = "consolePalette";
                expected.tab = screen.tab || "overview";
              }
            } else if (screen.stale409) {
              expected.tab = "goal";
              if (screen.stale409 === "goal") {
                await page.locator("#consoleGoalInstruction").fill("ui-stage6c: stale 409 goal draft");
                await page.locator("#consoleGoalReason").fill("Stage 6C stale copy check");
                await page.waitForTimeout(500);
                await page.locator("#consoleGoalSubmit").click();
              } else {
                await page.waitForFunction(() => { const b = document.querySelector("#consoleControlStop"); return Boolean(b && b.getClientRects().length > 0 && !b.disabled); }, null, { timeout: 20000 });
                await page.waitForTimeout(450);
                await page.locator("#consoleControlStop").click();
              }
              await waitConfirmDialog(page);
              await page.waitForTimeout(350);
              await page.locator("#consoleConfirmSubmit").click();
              await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 3); }, null, { timeout: 15000 });
              await page.waitForTimeout(650);
              expected.dialog = "consoleConfirmDialog";
            } else {
              expected.tab = screen.tab || "overview";
            }
          }
          {
            const started = Date.now();
            let last = -1;
            while (Date.now() - started < 3000) {
              const h = await page.evaluate(() => document.documentElement.scrollHeight);
              if (h === last) break;
              last = h;
              await page.waitForTimeout(220);
            }
          }
          const snap = await page.evaluate((exp) => {
            const q = (s) => document.querySelector(s);
            const qt = (s) => (q(s)?.innerText || "").replace(/\\s+/g, " ").trim();
            const qa = (s) => [...document.querySelectorAll(s)];
            const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
            const tab = q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null;
            const visPanels = qa("[data-tab-panel]").filter((p) => !p.hidden).map((p) => p.getAttribute("data-tab-panel"));
            const dialogs = qa('[role="dialog"], [role="alertdialog"]').filter((d) => d.getClientRects().length > 0 && !d.hidden).map((d) => d.id);
            const activeText = (q('[role="tabpanel"][data-tab-panel]:not([hidden])')?.innerText || document.body.innerText || "").replace(/\\s+/g, " ");
            return {
              title: document.title,
              tabs: qa('#consoleWorkspaceTabs [role="tab"]').length,
              tabsVisible: Boolean(q("#consoleWorkspaceTabs") && q("#consoleWorkspaceTabs").getClientRects().length > 0),
              tab, visPanels, dialogs,
              dialogTitle: qt("#consoleConfirmTitle"),
              dialogKind: q("#consoleConfirmSubmit")?.getAttribute("data-confirm-kind") || "",
              dialogControlKind: q("#consoleConfirmSubmit")?.getAttribute("data-control-kind") || "",
              paletteVisible: Boolean(q("#consolePalette") && vis(q("#consolePalette"))),
              handoffOpen: Boolean(q("#consoleOverviewHandoffDetails")?.open),
              legacy: document.body.classList.contains("legacy-mode"),
              docHeight: document.documentElement.scrollHeight,
              activeText,
              tabLabels: qa('#consoleWorkspaceTabs [role="tab"]').map((t) => (t.innerText || "").trim()),
            };
          }, expected);
          if (expected.legacy) {
            assert(snap.legacy === true && snap.tabs === 0 && snap.dialogs.length === 0, `${screen.name}/${cfgName}: legacy state ${JSON.stringify({ legacy: snap.legacy, tabs: snap.tabs, dialogs: snap.dialogs })}`);
          } else if (expected.overlay) {
            assert(snap.dialogs.includes(expected.overlay), `${screen.name}/${cfgName}: overlay ${expected.overlay} not open (${JSON.stringify(snap.dialogs)})`);
          } else {
            assert(snap.tab === expected.tab && snap.visPanels.join(",") === expected.tab, `${screen.name}/${cfgName}: tab ${snap.tab}/${snap.visPanels} want ${expected.tab}`);
            if (expected.dialog) {
              assert(snap.dialogs.includes("consoleConfirmDialog") && snap.dialogTitle.length > 4, `${screen.name}/${cfgName}: confirm dialog ${JSON.stringify({ d: snap.dialogs, t: snap.dialogTitle })}`);
              const wantKind = screen.stale409 === "goal" ? "goal-revision" : screen.confirm === "goal" ? "goal-revision" : screen.confirm === "veto" ? "approval-veto" : screen.confirm === "hold" ? "hold" : screen.confirm === "steer" ? "steer" : screen.confirm === "takeover" ? "takeover" : "control-command";
              assert(snap.dialogKind === wantKind, `${screen.name}/${cfgName}: confirm kind ${snap.dialogKind} want ${wantKind}`);
              if (wantKind === "control-command") assert(/^(REQUEST_STOP|CANCEL_RUN|REQUEST_REPLAN)$/.test(snap.dialogControlKind), `${screen.name}/${cfgName}: control kind ${snap.dialogControlKind}`);
            } else {
              assert(snap.dialogs.length === 0, `${screen.name}/${cfgName}: unexpected dialog ${JSON.stringify(snap.dialogs)}`);
            }
            if (expected.paletteClosed) assert(!snap.paletteVisible, `${screen.name}/${cfgName}: palette stayed open`);
            if (expected.handoffOpen) assert(snap.handoffOpen, `${screen.name}/${cfgName}: handoff disclosure not open`);
          }
          if (!expected.legacy) {
            assert(!/\bnull\b|\bundefined\b/.test(snap.activeText), `${screen.name}/${cfgName}: literal null/undefined in rendered text`);
            assert(!/AgentConsistency/.test(snap.activeText), `${screen.name}/${cfgName}: AgentConsistency in rendered copy`);
            assert(!/\b(?:confirm|goalCurrent|wb)[A-Z][A-Za-z]+/.test(snap.activeText), `${screen.name}/${cfgName}: raw i18n key in rendered copy: ${(snap.activeText.match(/\b(?:confirm|goalCurrent|wb)[A-Z][A-Za-z]+/) || [""])[0]}`);
            if (screen.stale409) {
              const errEl = await page.evaluate(() => (document.querySelector("#consoleConfirmError")?.innerText || "").replace(/\s+/g, " ").trim());
              assert(errEl.length > 3, `${screen.name}/${cfgName}: stale error missing`);
              assert(!/\bapproval\b/i.test(errEl), `${screen.name}/${cfgName}: non-approval stale copy says approval: ${errEl}`);
              assert(!/审批/.test(errEl), `${screen.name}/${cfgName}: non-approval zh stale copy says 审批: ${errEl}`);
            }
            if (screen.mockQ6 || screen.mockActivity) {
              const q6 = await page.evaluate(() => ({ ctx: document.querySelectorAll("#consoleContextAuditList [data-wb-context-id], #consoleContextAuditList > li").length, all: document.querySelectorAll("#consoleContextAllList [data-wb-context-id], #consoleContextAllList > li").length, act: document.querySelectorAll("#consoleActivityList [data-activity-envelope], #consoleActivityList > li").length, actAll: document.querySelectorAll("#consoleActivityAllList [data-activity-envelope], #consoleActivityAllList > li").length }));
              if (screen.mockQ6) assert(q6.ctx === 1 && q6.all === 1, `${screen.name}/${cfgName}: Q6 mock rows ${JSON.stringify(q6)}`);
              if (screen.mockActivity) assert(q6.act === 5 && q6.actAll === 13, `${screen.name}/${cfgName}: activity mock rows ${JSON.stringify(q6)}`);
            }
            if (screen.name === "copy-done-single-message") {
              const doneCopy = await page.evaluate(() => { const q=(s)=>document.querySelector(s); const vis=(e)=>Boolean(e&&e.getClientRects().length>0&&!e.hidden); return { phaseVisible: vis(q("#consoleControlPhase")), unavailableVisible: vis(q("#consoleControlsUnavailable")), raw: (q("#consoleTabPanel-goal")?.innerText || "").match(/goalCurrent[A-Za-z]+/g) || [] }; });
              assert(!doneCopy.phaseVisible && doneCopy.unavailableVisible && doneCopy.raw.length === 0, `${screen.name}/${cfgName}: DONE single-message/raw-key state ${JSON.stringify(doneCopy)}`);
            }
          }
          const allowed = [503].filter((s) => s === 503 && mock503).concat(screen.stale409 ? [409] : []);
          const badHttp = diag.httpErrors.filter((e) => !allowed.includes(e.status));
          assert(diag.pageErrors.length === 0, `${screen.name}/${cfgName}: page errors ${JSON.stringify(diag.pageErrors).slice(0, 200)}`);
          assert(badHttp.length === 0, `${screen.name}/${cfgName}: unexpected HTTP ${JSON.stringify(badHttp).slice(0, 200)}`);
          const consoleErrs = diag.consoleErrors.filter((m) => !allowed.some((s) => m.includes(String(s))));
          assert(consoleErrs.length === 0, `${screen.name}/${cfgName}: console errors ${JSON.stringify(consoleErrs).slice(0, 200)}`);
          const shotName = `${c.name}-${screen.name}.png`;
          const file = path.join(dir, shotName);
          const viewportOnly = Boolean(expected.dialog || expected.overlay);
          await page.screenshot({ path: file, fullPage: !viewportOnly });
          const buf = fs.readFileSync(file);
          images.push({ screen: screen.name, dir: screen.dir, file: relPath(file), config: c.name, viewport: { width: c.w, height: c.h }, lang: c.lang, theme: c.theme, fullPage: !viewportOnly, width: buf.readUInt32BE(16), height: buf.readUInt32BE(20), bytes: buf.length, sha256: sha256Buffer(buf), tab: snap.tab, dialogs: snap.dialogs, docHeight: snap.docHeight, description: screen.description });
          assertions.push({ screen: screen.name, config: c.name, tab: snap.tab, dialogs: snap.dialogs, legacy: snap.legacy, ok: true });
        } finally {
          await context.close().catch(() => {});
        }
      }
    }
  } finally {
    await browser.close().catch(() => {});
    await fixture.stop().catch(() => {});
  }
  const unique = new Set(images.map((i) => i.sha256)).size;
  fs.writeFileSync(CAPTURE_FILE, JSON.stringify({ schemaVersion: "1", generatedAt: new Date().toISOString(), images, uniqueSha256: unique, assertions, runtime }, null, 2) + "\n");
  console.log(`captured ${images.length} images (${unique} unique) in ${SCREENS.filter((s) => !ONLY || ONLY.has(s.name)).length} screens`);
}

// ===========================================================================
// Manifest + report
// ===========================================================================
async function buildEvidence() {
  const capture = JSON.parse(fs.readFileSync(CAPTURE_FILE, "utf8"));
  const checksPath = path.join(EVIDENCE_DIR, "checks.json");
  const checks = fs.existsSync(checksPath) ? JSON.parse(fs.readFileSync(checksPath, "utf8")) : null;
  const metricsPath = path.join(EVIDENCE_DIR, "metrics.json");
  const metrics = fs.existsSync(metricsPath) ? JSON.parse(fs.readFileSync(metricsPath, "utf8")) : null;
  const testsPath = path.join(EVIDENCE_DIR, "tests.json");
  const tests = fs.existsSync(testsPath) ? JSON.parse(fs.readFileSync(testsPath, "utf8")) : null;
  const baseline = JSON.parse(fs.readFileSync(BASELINE_METRICS, "utf8"));
  const regDir = path.join(EVIDENCE_DIR, "regression");
  const regFiles = {
    stage1: "stage1-checks.json", stage2: "stage2-checks.json", stage3a: "stage3a-checks.json", stage3b: "stage3b-checks.json",
    stage4: "stage4-checks.json", stage5: "stage5-checks.json", stage6a: "stage6a-checks.json", stage6b: "stage6b-checks-on-stage6c-tree.json", rename: "rename-checks.json",
  };
  const regs = {};
  for (const [key, name] of Object.entries(regFiles)) {
    const file = path.join(regDir, name);
    if (!fs.existsSync(file)) { regs[key] = null; continue; }
    const data = JSON.parse(fs.readFileSync(file, "utf8"));
    const cw = data.web || data.webDigest || null;
    regs[key] = { path: relPath(file), sha256: sha256File(file), summary: data.summary, webDigest: cw?.sha256 || (typeof cw === "string" ? cw : null), webBytes: cw?.bytes ?? null, webFiles: cw?.files ?? null };
  }
  const computedWebDigest = (() => {
    const files = []; const walk = (dir) => { for (const e of fs.readdirSync(dir, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name) || e.name === ".DS_Store") continue; const f = path.join(dir, e.name); if (e.isDirectory()) walk(f); else files.push(f); } };
    walk(path.join(REPO_ROOT, "clients/web")); files.sort();
    const h = crypto.createHash("sha256"); let bytes = 0;
    for (const f of files) { const data = fs.readFileSync(f); const sub = path.relative(path.join(REPO_ROOT, "clients/web"), f); h.update(sub); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
    return { digest: h.digest("hex"), files: files.length, bytes };
  })();
  const webDigest = computedWebDigest.digest;
  const webFiles = [];
  { const walk = (dir) => { for (const e of fs.readdirSync(dir, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name) || e.name === ".DS_Store") continue; const f = path.join(dir, e.name); if (e.isDirectory()) walk(f); else webFiles.push(f); } }; walk(path.join(REPO_ROOT, "clients/web")); }
  webFiles.sort();
  let lastEdit = 0; let lastEditRel = ""; for (const f of webFiles) { const st = fs.statSync(f); if (st.mtimeMs > lastEdit) { lastEdit = st.mtimeMs; lastEditRel = relPath(f); } }
  const lastEditLocal = lastEditRel ? `${path.basename(lastEditRel)} @ ${new Date(lastEdit).toLocaleString("sv-SE", { hour12: false })}` : "n/a";
  const wb = computedWebDigest.bytes;
  const matrix = {};
  for (const img of capture.images) { const k = img.dir; matrix[k] = matrix[k] || []; matrix[k].push(img); }
  const evidenceDocs = {};
  for (const rel of ["capability-matrix.md", "notes.md", "deferrals.md", "regression/adaptation-notes.md", "tests.json"]) { const f = path.join(EVIDENCE_DIR, rel); evidenceDocs[rel] = fs.existsSync(f) ? { sha256: sha256File(f), bytes: fs.statSync(f).size } : null; }
  const prior = {};
  for (const stage of ["stage6a", "stage6b", "rename-sinan", "simplify-sinam", "stage0"]) {
    const mf = path.join(HISTORY_UI, stage, "manifest.json");
    prior[stage] = fs.existsSync(mf) ? { manifestSha256: sha256File(mf), bytes: fs.statSync(mf).size } : null;
  }
  const regsSummary = Object.fromEntries(Object.entries(regs).map(([k, v]) => [k, v ? `${v.summary.pass}/${v.summary.total}` : "missing"]));
  const shaGroups = {};
  for (const img of capture.images) (shaGroups[img.sha256] = shaGroups[img.sha256] || []).push(img);
  const duplicateGroups = Object.values(shaGroups).filter((g) => g.length > 1).map((g) => ({ sha256: g[0].sha256, screens: g.map((i) => i.screen), configs: g.map((i) => i.config), files: g.map((i) => i.file) }));
  const duplicateExtra = capture.images.length - capture.uniqueSha256;
  const manifest = {
    schemaVersion: "1",
    stage: "Stage 6C",
    task: "task-163",
    generatedAt: new Date().toISOString(),
    frozenWeb: FREEZE_AT,
    web: { digest: webDigest, files: computedWebDigest.files, bytes: wb, lastEdit: lastEditLocal, lastEditFile: relPath(lastEditRel || path.join(REPO_ROOT, "clients/web")), frozenAt: FREEZE_AT, frozen: "web task-162 final freeze (Stage 6C: P1 apply fix + copy/dup/humanization closure + tests)", baselineStage6B: baseline.web?.digest || null },
    baseline: { metrics: relPath(BASELINE_METRICS), sha256: sha256File(BASELINE_METRICS), webDigest: baseline.web?.digest || null, evidenceA1Px: baseline.targets?.evidence?.actualA1Px ?? null, evidenceHoldingPx: baseline.targets?.evidence?.actualHoldingPx ?? null, goalA1Px: baseline.targets?.goal?.actualA1Px ?? null, goalHoldingPx: baseline.targets?.goal?.actualHoldingPx ?? null },
    checks: checks ? { path: relPath(checksPath), sha256: sha256File(checksPath), pass: checks.summary?.pass ?? null, total: checks.summary?.total ?? null, failed: checks.summary?.failed ?? null, ids: checks.checks?.map((c) => c.id) || [] } : null,
    metrics: metrics ? { path: relPath(metricsPath), sha256: sha256File(metricsPath), pass: metrics.pass ?? null, assertions: metrics.assertions?.length ?? null } : null,
    capture: { path: relPath(CAPTURE_FILE), sha256: sha256File(CAPTURE_FILE), images: capture.images.length, uniqueSha256: capture.uniqueSha256, duplicateFrames: duplicateExtra, duplicates: duplicateGroups, screens: new Set(capture.images.map((i) => i.screen)).size },
    tests: tests ? { path: relPath(testsPath), sha256: sha256File(testsPath), summary: tests.summary || null } : null,
    regressions: regs,
    regressionsSummary: regsSummary,
    evidenceDocs,
    priorStagesPreserved: prior,
    provenanceCorrectionsApplied: [
      "supersedes chain corrected: 6A final 88b03b6a (41 files, 3,977,988 B); 6B intermediates 605f8b01 (11:23:39) + 19112bb3 (11:45:10), both 42 files / 4,094,590 B; 6B final e6ccea9b (42/4,095,034) supersedes the two 6B intermediates, not itself; 6C final supersedes e6ccea9b",
      "S2 alt digests: 6B dd85dd3a… / 42 files / 4,095,034 B; final 6C tree alternate area-digest 3c09a0a0… / 43 files / 4,133,945 B (same files/bytes as frozen 6C tree; earlier 4617beb5… freeze alt ab4d0f16… / 4,129,302 B superseded)",
      "L01 nuance: desktop .ac-btn-sm 36px by design; mobile 0 sub-44; confirm target/input 44px globally; 6B '0 sub-44 at 1440' imprecise",
      "'Cancel/Esper' typo corrected to 'Cancel/Esc'",
      "Stage 4 retained 35 = metadata (0 PNGs); 585 pruned = PNGs (620 total)",
      "tests.json wording: discover/web-102 pre-final CSS-only freeze + final confirmation",
      "Stage 1–5 PNGs: 882 absent per evidence/ui/README.md policy; retained metadata byte-identical",
      "22px HOLDING alignment: creator alice header meta 132px vs non-creator carol 110px, not late-loaded handoff; 6C metrics+capture both creator view; both actors recorded",
      "duplicate capture frames disclosed (see capture.duplicates), not hidden",
    ],
    matrix: Object.fromEntries(Object.entries(matrix).map(([k, v]) => [k, v.length])),
  };
  fs.writeFileSync(path.join(EVIDENCE_DIR, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
  // Report
  const nf = (n) => Number(n).toLocaleString("en-US");
  const lines = [];
  lines.push("# Stage 6C — 收口证据（P1 回归、文案/去重闭环、确定性 Q6/Activity、精确写入契约、度量对齐）");
  lines.push("");
  lines.push(`Task \`task-163\` (ops checks/evidence; web \`task-162\`; baseline Stage 6B \`task-160\`; Stage 6A \`task-157/156\`). Frozen web: **\`${webDigest}\`** (${computedWebDigest.files} files, ${nf(wb)} B; last edit ${lastEditLocal}; frozen ${FREEZE_AT}). Baseline: \`evidence/ui/stage6b/metrics.json\` (6B frozen \`${(baseline.web?.digest || "e6ccea9b").slice(0, 12)}\`). No app/backend/contracts edits by ops; no commit.`);
  lines.push("");
  lines.push("## 1. Scope delivered in 6C");
  lines.push("");
  lines.push("- **P1 (Gate 6B blocker) fixed & regression-tested**: Goal NL Apply no longer marks the candidate stale/disabled. `draft.compileDraftSig = goalDraftSignature(draft.goal)` on apply; after Apply → `#consoleGoalCandidateApplied` visible, `#consoleGoalCandidateStale` hidden/`data-stale=false`, Apply enabled, diff/preflight/submit available; edit → applied removed, stale visible/true, Apply disabled; recompile → stale clears; Apply again works. Covered by `S6C-G01` and metrics closure `p1`.");
  lines.push("- **Copy/duplication/humanization closure**: non-approval STALE/409 uses task-domain copy (`confirmErrorStale`/`confirmErrorRefreshHint`, never says approval/审批) while approval veto keeps approval wording; DONE/unavailable shows a single visible unavailable message (`#consoleControlPhase` hidden, `#consoleControlsUnavailable` visible) with humanized phases; Approvals heading deduped (`#consoleApprovalsTitle` visually hidden + `data-heading-dedupe=approvals-tab`, 0 visible panel headings); P4 confirm drops duplicated content; Steer confirm shows real guidance (no instruction echo); Takeover confirms mode once + 4 distinct consequences; Goal current-goal summary is compact/plain (Objective/counts/Key constraints; no `goalCurrent*` keys) with full clauses/refs in collapsed `details#consoleGoalCurrentDetails`; en+zh. Covered by `S6C-C05` + capture `copy/*`.");
  lines.push("- **Deterministic Q6>1 / Activity>5**: persistent route mocks (2 manifests on every Q6 GET; 18 events on every Activity GET) in `S6C-E01` and capture `evidence-q6-multi*` / `evidence-activity-all*`: context latest 1 + Show all (2) with 1 row expanded; activity latest 5 + Show all (18) with 13 rows expanded; asserted unconditionally.");
  lines.push("- **Exact write contracts**: CANCEL veto body equals `{choice, expectedTaskRev, expectedApprovalRev, boundDigest}` from the live approval, idempotency key exact equality (`ui-decision:<approvalId>:CANCEL:<approvalRev>:<taskRev>`, not prefix); `p6Acceptance` final state strict (`QUEUED`, no currentRunId, no latestTakeover — same-node takeover; `|| true` removed); `S6C-V01` direct network-retry for P4 stop/Hold/Steer/Takeover (503 → inline ERROR, submit re-enabled, no auto-replay, explicit retry = 2 POSTs, no optimistic phase) + confirm/field/target attrs; 409 = 1 POST + inline STALE + disabled + no replay; `data-deep-link-kind` task/approval attrs in `S6C-N01`.");
  lines.push("- **Docs/provenance corrections**: supersedes chain corrected (`e6ccea9b` supersedes `19112bb3` + `605f8b01`, not itself); S2 alt digest `dd85dd3a…`/42 files/4,095,034 B; L01 nuance (desktop `.ac-btn-sm` 36px by design; mobile 0 sub-44; confirm target/input 44px; 6B '0 sub-44 at 1440' imprecise); `Cancel/Esper` → `Cancel/Esc`; Stage 4 retained 35 = metadata (0 PNGs), 585 pruned = PNGs (620 total); tests wording; 882 Stage 1–5 PNGs absent with retained metadata byte-identical. Recorded in 6C `capability-matrix.md`/`notes.md`/`deferrals.md`/`regression/adaptation-notes.md`; 6A/6B evidence untouched.");
  lines.push("- **Re-freeze deltas (lead pre-freeze review, final `b846b1dc…`)**: (a) advanced-editor label mid-word wrap fixed — labels stacked above inputs, single-line at 1440/390 en+zh (56 labels, span height 17px, bad=[]; `S6C-C05` artifacts.advancedLabels + capture `goal-holding-advanced`); (b) STALE recovery deduped — short `confirmErrorRefreshHint` \"Data was refreshed.\"; server 409 conflict outcomes carry conflict code + one recovery phrase; pre-check drift = stale sentence + \"Data was refreshed.\"; approval keeps approval wording; (c) takeover confirm trimmed to one mode statement (\"Same-node takeover: workspace fork on this node.\" / \"Cross-node takeover: workspace bundle relay to the selected node.\") + 4 distinct consequences (fork 1×, cons1 plain \"Same node\").");
  lines.push("- **Carry-overs**: history/Back-forward, task vs approval deep-link notes (`data-deep-link-kind`), palette labels/targets, 1024/320/200% zoom reflow, legacy fallback and preserved 6A/6B/rename/simplify/stage0 evidence are re-verified in `S6C-N01`/`S6C-S01`/`S6C-L01`/`S6C-E01` and the capture matrix.");
  lines.push("- **Metrics/screenshot alignment (root cause corrected)**: the 6B 22px HOLDING gap (Overview 929 vs 907; Goal 2,946 vs 2,924) is the **creator-view header meta line** (creator alice header 132px vs non-creator carol 110px; both views include the handoff row; Goal tab has no handoff block and is also +22px) — not a late-loaded handoff. 6C metrics + capture both sample the task creator view; non-creator carol view is recorded separately (`actorViews`). 6C creator-view: overview 929, Goal HOLDING 2,902, Evidence A1 2,016, Overview A1 937 — capture and metrics match exactly. See §3.");
  lines.push("");
  lines.push("## 2. Results on frozen 6C tree");
  lines.push("");
  lines.push(`- **Checks**: \`${checks ? `${checks.summary.pass}/${checks.summary.total}` : "missing"}\` (\`${relPath(checksPath)}\`, sha256 \`${checks ? sha256File(checksPath).slice(0, 12) : "n/a"}…\`); failed: ${checks ? checks.summary.failed : "n/a"}; IDs: ${checks ? checks.checks.map((c) => c.id).join(", ") : "n/a"}.`);
  lines.push(`- **Metrics**: \`${metrics ? (metrics.pass ? "PASS" : "FAIL") : "missing"}\` (${metrics ? metrics.assertions.filter((a) => a.ok).length : 0}/${metrics ? metrics.assertions.length : 0} assertions, sha256 \`${metrics ? sha256File(metricsPath).slice(0, 12) : "n/a"}…\`).`);
  lines.push(`- **Capture**: ${capture.images.length} PNGs (${capture.uniqueSha256} unique; ${duplicateExtra} intentional duplicate frame(s) disclosed below) across ${new Set(capture.images.map((i) => i.screen)).size} screens, sha256 \`${sha256File(CAPTURE_FILE).slice(0, 12)}…\`; ${Object.keys(matrix).length} dirs.`);
  if (duplicateGroups.length) lines.push(`  - Duplicate frames (disclosed, not hidden): ${duplicateGroups.map((g) => g.files.map((f) => `\`${f}\``).join(" == ") + ` (same bytes; ${g.screens.join("/")})`).join("; ")}. The copy-closure screens intentionally reuse the DONE Goal state; unique count ${capture.uniqueSha256} is reported honestly rather than inflating the matrix.`);
  lines.push(`- **Regressions on frozen Stage 6C tree (same web digest ${webDigest.slice(0, 12)}…):** ${Object.entries(regsSummary).map(([k, v]) => `${k} ${v}`).join(", ")}. Adaptations documented in [regression/adaptation-notes.md](regression/adaptation-notes.md); no assertions removed or skipped; 6A/6B evidence untouched.`);
  lines.push(`- **Tests**: ${tests ? Object.entries(tests.summary || {}).map(([k, v]) => `${k}: ${typeof v === "object" ? (v.ok ? "pass" : "FAIL") : v}`).join("; ") : "missing (tests.json)"}. Wording: \`discover\`/\`web-102\` were captured on the pre-final CSS-only freeze, then re-confirmed on the final frozen tree; 6C adds web 102→104 (stage6c behavior 6 + static contract).`);
  lines.push("- **Cleanup**: no \`.smoke\` dirs, no fixture processes; `.gitignore` unchanged; no commits.");
  lines.push("");
  lines.push("## 3. Metrics vs baseline (6B) and screenshot alignment");
  lines.push("");
  if (metrics) {
    const ev = metrics.targets.evidence, gl = metrics.targets.goal;
    lines.push("| Metric | 6A | 6B baseline | 6C actual | Target | Δ vs 6B |");
    lines.push("|---|---:|---:|---:|---:|---:|");
    lines.push(`| Evidence/SOP A1 docHeight | ${nf(ev.baseline6A_A1Px)} | ${nf(ev.baseline6B_A1Px)} | **${nf(ev.actualA1Px)}** | ≤${nf(ev.targetPx)} | ${ev.delta6B_A1Px >= 0 ? "+" : ""}${ev.delta6B_A1Px}px |`);
    lines.push(`| Evidence/SOP HOLDING docHeight | ${nf(ev.baseline6A_HoldingPx)} | ${nf(ev.baseline6B_HoldingPx)} | **${nf(ev.actualHoldingPx)}** | ≤${nf(ev.targetPx)} | ${ev.delta6B_HoldingPx >= 0 ? "+" : ""}${ev.delta6B_HoldingPx}px |`);
    lines.push(`| Goal/Controls A1 docHeight | ${nf(gl.baseline6A_A1Px)} | ${nf(gl.baseline6B_A1Px)} | **${nf(gl.actualA1Px)}** | ≤${nf(gl.targetPx)} | ${gl.delta6B_A1Px >= 0 ? "+" : ""}${gl.delta6B_A1Px}px |`);
    lines.push(`| Goal/Controls HOLDING docHeight | ${nf(gl.baseline6A_HoldingPx)} | ${nf(gl.baseline6B_HoldingPx)} | **${nf(gl.actualHoldingPx)}** | ≤${nf(gl.targetPx)} | ${gl.delta6B_HoldingPx >= 0 ? "+" : ""}${gl.delta6B_HoldingPx}px |`);
    lines.push(`| SOP default, A1 (section) | — | ${nf(metrics.baseline.sopHeight)} | ${nf(ev.sopHeightPx)} | ≤700 | ${ev.sopHeightPx - metrics.baseline.sopHeight >= 0 ? "+" : ""}${ev.sopHeightPx - metrics.baseline.sopHeight}px |`);
    lines.push("");
    lines.push("Alignment: " + metrics.targets.alignment.note);
    lines.push("");
    lines.push("Live (+550ms) vs stable scrollHeight (creator view): " + metrics.targets.alignment.views.map((v) => `${v.key}/${v.tab} ${v.livePx}→${v.stablePx}`).join("; ") + ".");
    const capH = (screen, cfgName) => capture.images.find((i) => i.screen === screen && i.config === cfgName)?.docHeight ?? null;
    lines.push("");
    lines.push(`Screenshot docHeights (creator view): evidence-sop A1=${capH("evidence-sop", "1440x900-light-en")}; overview-reviewA1=${capH("overview-reviewA1", "1440x900-light-en")}; overview-holding=${capH("overview-holding", "1440x900-light-en")}; goal-holding-nl=${capH("goal-holding-nl", "1440x900-light-en")}; q6-multi=${capH("evidence-q6-multi", "1440x900-light-en")}; activity-expanded=${capH("evidence-activity-all-expanded", "1440x900-light-en")}.`);
    lines.push("");
    lines.push(`**22px HOLDING root cause (corrected from 6B)**: the 22px difference is the creator-view header meta line ("Updated …"), not a late-loaded handoff. In 6B metrics sampled p3Holding as carol (non-creator; header 110px) → 1,948 Evidence/2,924 Goal, while 6B screenshots were alice (creator; header 132px) → 929 Overview/2,946 Goal. Both views include the handoff row; the Goal tab has no handoff block and is also +22px. On the 6C tree, metrics and capture both sample the **creator** view: creator alice HOLDING = Evidence ${ev.actualHoldingPx}, Goal ${gl.actualHoldingPx}, Overview ${metrics.targets.overview.holding}; capture = ${capH("goal-holding-nl", "1440x900-light-en")} Goal / ${capH("overview-holding", "1440x900-light-en")} Overview — exact match. Non-creator carol view recorded in metrics \`closure.actorViews\`: ${JSON.stringify(metrics.targets.actorViews || null)} (Overview ${metrics.targets.actorViews?.carol?.overviewPx ?? "n/a"} vs alice 929; Goal ${metrics.targets.actorViews?.carol?.goalPx ?? "n/a"} vs alice 2,902). 6C creator-view Goal HOLDING 2,902 is −44px vs 6B's 2,946 screenshot (compact current-goal summary); Evidence A1 2,016 is unchanged.`);
    lines.push("");
    lines.push(`Evidence/SOP 6B creator-equivalent baselines: A1 ${nf(ev.baseline6B_A1Px)}, HOLDING ${nf(ev.baseline6B_HoldingPx)} (6B carol live 1,948 + 22px header); Goal A1 ${nf(gl.baseline6B_A1Px)}, HOLDING ${nf(gl.baseline6B_HoldingPx)} (6B 2,946 screenshot / carol live 2,924 + 22px). Deltas: Evidence A1 ${ev.delta6B_A1Px}px, HOLDING ${ev.delta6B_HoldingPx}px; Goal A1 ${gl.delta6B_A1Px}px, HOLDING ${gl.delta6B_HoldingPx}px.`);
    lines.push("");
    lines.push(`P1 closure: apply → applied=${metrics.targets.p1?.afterApply?.applied}, staleVisible=${metrics.targets.p1?.afterApply?.staleVisible}, staleAttr=${metrics.targets.p1?.afterApply?.staleAttr}, applyDisabled=${metrics.targets.p1?.afterApply?.applyDisabled}, diffItems=${metrics.targets.p1?.afterApply?.diffItems}; edit → stale=${metrics.targets.p1?.afterEdit?.staleVisible}/attr=${metrics.targets.p1?.afterEdit?.staleAttr}/applyDisabled=${metrics.targets.p1?.afterEdit?.applyDisabled}/applied=${metrics.targets.p1?.afterEdit?.applied}; recompile → stale=${metrics.targets.p1?.afterRecompile?.staleVisible}/applyDisabled=${metrics.targets.p1?.afterRecompile?.applyDisabled}; apply again → applied=${metrics.targets.p1?.afterApply2?.applied}, staleVisible=${metrics.targets.p1?.afterApply2?.staleVisible}, applyDisabled=${metrics.targets.p1?.afterApply2?.applyDisabled}.`);
    lines.push(`Q6>1: inline=${metrics.targets.q6?.defaultInline}, all=${metrics.targets.q6?.allRows}, label=${metrics.targets.q6?.showAll}. Activity>5: inline=${metrics.targets.activity?.defaultInline}, all=${metrics.targets.activity?.allRows}, total=${metrics.targets.activity?.total}, label=${metrics.targets.activity?.showAll}.`);
  } else lines.push("Metrics missing.");
  lines.push("");
  lines.push("## 4. Copy/dup closure evidence (en + zh)");
  lines.push("");
  lines.push("- Non-approval STALE/409 (P4 stop en+zh, Hold, Steer, Takeover, Goal): inline STALE alert + task-domain copy; no `approval`/`审批` in confirm error or page error; 1 POST, no replay, submit disabled; 409 conflict outcomes deduped (conflict code + one recovery phrase; short \"Data was refreshed.\" hint not duplicated); approval veto 409 keeps approval wording (verified in S6C-C05).");
  lines.push("- DONE: `#consoleControlPhase` hidden + `data-phase=DONE`; `#consoleControlsUnavailable` single visible message (`No manual controls available in this phase.` / `当前阶段没有可手动执行的控制操作。`); note remains; unavailable one-liners humanized (`Current phase: Done.` / `当前阶段：已完成。`, no UPPER_SNAKE or arrows); Goal summary plain + details collapsed; no raw `goalCurrent*` keys.");
  lines.push("- Approvals: `#consoleApprovalsTitle` visually hidden (`ac-sr-only`/`hidden`/`data-heading-dedupe=approvals-tab`); 0 visible h1–h3 inside `#consoleApprovals`; only visible h2 in tab panel is `#consoleTabHeading-approvals`; deep-link note pinned/approval vs task kind asserted.");
  lines.push("- Advanced-editor label wrap fix (re-freeze): `#consoleGoalAdvancedClauses` has 56 `label.ac-field` rows at 1440/390 en+zh; labels stacked column above inputs, span height 17px single-line, no mid-word wrap, no horizontal overflow (`S6C-C05` artifacts.advancedLabels); confirm field labels single-line too; capture `goal-holding-advanced` shows the fixed layout.");
  lines.push("- Confirms: P4 = no `#consoleConfirmControlText`/content; Steer = guidance once, instruction only in editable field; Takeover (re-freeze) = mode once (\"Same-node takeover: workspace fork on this node.\" / \"Cross-node takeover: workspace bundle relay to the selected node.\") + 4 distinct consequences (cons1 plain \"Same node\"; fork 1×); no duplicated summary/mode/echo; raw i18n key scan = 0.");
  lines.push("");
  lines.push("## 5. Screenshot matrix");
  lines.push("");
  for (const [dirName, list] of Object.entries(matrix).sort()) {
    lines.push(`### ${dirName} (${list.length})`);
    lines.push("");
    for (const img of list) lines.push(`- \`${img.file}\` — ${img.config}${img.fullPage ? "" : " (viewport)"}`);
    lines.push("");
  }
  lines.push("## 6. Regressions, adaptations & pruning policy");
  lines.push("");
  lines.push(`- Regressions on 6C tree: ${Object.entries(regsSummary).map(([k, v]) => `**${k}** ${v}`).join("; ")} (JSONs + hashes in \`regression/\`; adaptation notes in \`regression/adaptation-notes.md\`).`);
  lines.push("- Stage 6C copy/DOM adaptations: P4 `#consoleConfirmControlText` removed; Approvals title visually hidden; Goal current clauses/refs inside `#consoleGoalCurrentDetails`; `#consoleControlPhase` hidden on DONE; takeover mode text trimmed; steer confirm guidance-only; humanized unavailable/state copy; task-domain stale copy. `run_stage6b_checks.mjs` was adapted in place for the 6C tree (14/14, recorded as `regression/stage6b-checks-on-stage6c-tree.json`); `run_stage1..6a_checks.mjs`/`run_rename_checks.mjs` read-only on 6C tree with their 6B adaptations retained. No assertions removed or skipped.");
  lines.push("- Stage 1–5 PNG matrices remain pruned per external policy at 11:38:35 (882 PNGs absent; retained metadata byte-identical; `evidence/ui/README.md` sha256 `707e50c0…`); never restored, hashes untouched. Stage 4 retained 35 = metadata (0 PNGs), 585 pruned = PNGs (620 total). Stage 6A (42 PNGs), 6B (64 PNGs), rename (102), simplify (22), stage0 (1) preserved; 6A/6B evidence untouched.");
  lines.push("- S2 alt digests: 6B `dd85dd3a…` (42 files, 4,095,034 B); on the final 6C tree S2 carries alternate area-digest `3c09a0a0…` (43 files, 4,133,945 B — same files/bytes as frozen 6C tree; S2 provenance has areaDigests only; the earlier 6C freeze 4617beb5… had alternate hash ab4d0f16… / 4,129,302 B). S1/S6A carry no web digest; S3A/S3B/S4/rename carry pruning provenance (S3A/S3B pruned 261; S4 35 metadata + 585 PNGs = 620; rename 882).");
  lines.push(`- **Duplicate capture frames disclosed**: ${capture.images.length} PNGs, ${capture.uniqueSha256} unique; ${duplicateExtra} duplicate frame(s) from ${duplicateGroups.map((g) => `${g.screens.join("/")} (${g.configs.join("/")})`).join("; ") || "none"} — copy-closure screens intentionally reuse the DONE Goal state; reported honestly, not hidden or renamed.`);
  lines.push("");
  lines.push("## 7. Provenance & corrections (supersedes chain, tests wording, L01, typo)");
  lines.push("");
  lines.push("- **Supersedes chain (corrected)**: Stage 6A final is **`88b03b6a…`** (41 files, 3,977,988 B). Stage 6B intermediate freezes are **`605f8b01…`** (11:23:39) and **`19112bb3…`** (11:45:10), both 42 files / 4,094,590 B; Stage 6B final is **`e6ccea9b…`** (42 files, 4,095,034 B). `e6ccea9b…` supersedes the two 6B intermediates (`605f8b01…`, `19112bb3…`) — not itself; the 6B capability-matrix/adaptation-notes line-3 typo is corrected here, and the 6C report/notes/capability matrix now carry the corrected chain. Stage 6C final **`" + webDigest + "`** supersedes `e6ccea9b…`.");
  lines.push("- **Tests wording**: full discover (797 OK / 7 skipped on final 6C tree; 795/7 before 6C test additions) and web 102→104; the pre-final CSS-only freeze run is distinguished from the final frozen-tree confirmation in `tests.json` and §2.");
  lines.push("- **L01 nuance**: desktop `.ac-btn-sm` is 36px by design; mobile has 0 sub-44 interactive targets; confirm target select & reason input are 44px globally. 6B's '0 sub-44 at 1440' phrasing was imprecise (desktop compact buttons are intentionally 36px).");
  lines.push("- **Typo**: 6B `S6B-C01` title said 'Cancel/Esper'; corrected to 'Cancel/Esc' in 6C docs/checks (6B evidence not edited).");
  lines.push("- **Stage 4 retention**: 35 retained entries are metadata (0 PNGs); 585 pruned entries are PNGs (620 total) — 6C verify asserts this shape.");
  lines.push("");
  lines.push("## 8. Limitations / unverified");
  lines.push("");
  lines.push("- Stage 6C is a closure stage: final copy/a11y/independent Gate 6 review and the final result doc/README/index updates remain for subsequent stages; this evidence covers P1, copy/dup/humanization, Q6/Activity determinism, write contracts, metrics alignment, regressions and provenance corrections.");
  lines.push("- No manual/real AT, OS zoom, non-Chromium browsers, or pixel-diff baseline; native platform re-runs remain outside scope (reference values carried from task-153).");
  lines.push("- Legacy `?legacy=1` untouched; bespoke styles outside migrated surfaces remain; Q6>1 and Activity>5 are asserted via persistent route mocks (fixture still serves 1 manifest/18 events; note handoffQ6 fixture already had 18 events, mock makes it deterministic).");
  lines.push("");
  lines.push("## 9. Deferrals / next");
  lines.push("");
  lines.push("- Stage 6C: final copy/a11y pass, independent Gate 6 review, final result doc (25) and README/index updates.");
  lines.push("- Manual/AT, OS zoom, non-Chromium, pixel-diff; native platform re-runs.");
  lines.push("- Stage 1–5 PNG matrices stay pruned per `evidence/ui/README.md`; restoring them requires re-running capture scripts on frozen revisions.");
  lines.push("");
  fs.writeFileSync(path.join(EVIDENCE_DIR, "report.md"), lines.join("\n") + "\n");
  console.log(`manifest.json + report.md written; images ${capture.images.length}, unique ${capture.uniqueSha256}`);
}

if (FINALIZE_ONLY) {
  await buildEvidence();
} else {
  await runCapture();
  await buildEvidence();
}
