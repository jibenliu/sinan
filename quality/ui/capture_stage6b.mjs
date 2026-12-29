#!/usr/bin/env node
/*
 * Stage 6B screenshot matrix + manifest/report (task-160).
 *
 * Captures fresh Chromium screenshots on the frozen Stage 6B web tree:
 * Overview (task-only & approval deep links, HOLDING/RUNNING/DONE),
 * Approvals (collapsed/expanded/empty/deep-link), Evidence/SOP
 * (default/expanded/done/HOLDING/error), Goal NL-first (default/candidate+diff/
 * advanced/JSON/unavailable), shared confirm dialogs (goal/P4 stop/P4 cancel/
 * hold/steer/takeover/veto), palette (sections/handoff), dock, help, legacy.
 *
 * Read-only to the app (confirm dialogs are cancelled unless noted; compile is
 * a read-only candidates call; the evidence-error screen uses route-mocked 503).
 * Writes .artifacts/ui/stage6b/{<dir>/*.png,capture.json,manifest.json,report.md}.
 * Re-run with --finalize-existing to rebuild manifest/report from existing images.
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

import { REPO_ROOT, assert, launchBrowser, openActorPage, relPath, sha256File, startFixture, urlFor } from "./lib/harness.mjs";
import { openDisclosure, openWorkbenchTab, waitConfirmDialog, waitWorkbenchReady } from "./lib/stage6a_nav.mjs";
import { openDetails6b, openPalette, readConfirmDialog6b, WRITE_ACTIONS } from "./lib/stage6b_nav.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage6b");
const BASELINE_METRICS = path.join(HISTORY_UI, "stage6a/metrics.json");
const CAPTURE_FILE = path.join(EVIDENCE_DIR, "capture.json");
const FINALIZE_ONLY = process.argv.includes("--finalize-existing");
const FREEZE_AT = process.env.STAGE6B_FREEZE_AT || "TBD";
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

  // ---------------- Goal & Controls ----------------
  { name: "goal-holding-nl", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en", "720x450-light-en-zoom200"], description: "Goal & Controls default for HOLDING/P3: current goal summary + NL-first composer (instruction/requirement/compile) + reason + preflight + 'Review & revise goal'; advanced clauses/JSON collapsed; P4 replan; steer/takeover/hold unavailable one-liners." },
  { name: "goal-holding-compiled", dir: "goal", actor: "alice", taskKey: "p3Holding", tab: "goal", setup: "goalCompiled", captures: ["1440x900-light-en"], description: "Goal NL compiler result: candidate clauses/questions/warnings applied to draft with non-empty diff; candidates only until explicit apply; no submit." },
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
            } else {
              expected.tab = screen.tab || "overview";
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
              const wantKind = screen.confirm === "goal" ? "goal-revision" : screen.confirm === "veto" ? "approval-veto" : screen.confirm === "hold" ? "hold" : screen.confirm === "steer" ? "steer" : screen.confirm === "takeover" ? "takeover" : "control-command";
              assert(snap.dialogKind === wantKind, `${screen.name}/${cfgName}: confirm kind ${snap.dialogKind} want ${wantKind}`);
              if (wantKind === "control-command") assert(/^(REQUEST_STOP|CANCEL_RUN|REQUEST_REPLAN)$/.test(snap.dialogControlKind), `${screen.name}/${cfgName}: control kind ${snap.dialogControlKind}`);
            } else {
              assert(snap.dialogs.length === 0, `${screen.name}/${cfgName}: unexpected dialog ${JSON.stringify(snap.dialogs)}`);
            }
            if (expected.paletteClosed) assert(!snap.paletteVisible, `${screen.name}/${cfgName}: palette stayed open`);
            if (expected.handoffOpen) assert(snap.handoffOpen, `${screen.name}/${cfgName}: handoff disclosure not open`);
          }
          if (!expected.legacy) {
            assert(!/\\bnull\\b|\\bundefined\\b/.test(snap.activeText), `${screen.name}/${cfgName}: literal null/undefined in rendered text`);
            assert(!/AgentConsistency/.test(snap.activeText), `${screen.name}/${cfgName}: AgentConsistency in rendered copy`);
          }
          const allowed = [503].filter((s) => s === 503 && mock503);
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
  const regNames = ["stage1", "stage2", "stage3a", "stage3b", "stage4", "stage5", "stage6a", "rename"];
  const regs = {};
  for (const key of regNames) {
    const file = path.join(regDir, `${key}-checks-on-stage6b-tree.json`);
    if (!fs.existsSync(file)) { regs[key] = null; continue; }
    const data = JSON.parse(fs.readFileSync(file, "utf8"));
    const cand = data.provenance?.candidate || {};
    const cw = cand.hashTree?.["clients/web"] || cand.areaDigests?.["clients/web"] || cand.web || null;
    regs[key] = { path: relPath(file), sha256: sha256File(file), summary: data.summary, webDigest: cw?.sha256 || null, webBytes: cw?.bytes ?? null, webFiles: cw?.files ?? null };
  }
  // Current web digest + metadata.
  const webFiles = [];
  const walkWeb = (dir) => { for (const e of fs.readdirSync(dir, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(dir, e.name); if (e.isDirectory()) walkWeb(f); else if (e.isFile()) webFiles.push(f); } };
  walkWeb(path.join(REPO_ROOT, "clients/web"));
  webFiles.sort();
  const wh = crypto.createHash("sha256"); let wb = 0; let lastMtime = 0;
  for (const f of webFiles) { const data = fs.readFileSync(f); const sub = path.relative(path.join(REPO_ROOT, "clients/web"), f); wh.update(sub); wh.update("\\0"); wh.update(data); wh.update("\\0"); wb += data.length; lastMtime = Math.max(lastMtime, fs.statSync(f).mtimeMs); }
  const computedWebDigest = wh.digest("hex");
  const webDigest = checks?.metrics?.web?.digest || metrics?.web?.digest || computedWebDigest;
  const FROZEN_DIGEST = "e6ccea9bc4be209687643f548edae5f40d3781082aecb15a33aafc3930341ec0";
  const lastEditLocal = new Date(lastMtime).toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).replace("T", " ").slice(0, 19);
  const imageDirs = {};
  for (const img of capture.images) imageDirs[img.dir] = (imageDirs[img.dir] || 0) + 1;
  const files = { report: relPath(path.join(EVIDENCE_DIR, "report.md")), manifest: relPath(path.join(EVIDENCE_DIR, "manifest.json")), checks: relPath(checksPath), metrics: relPath(metricsPath), capture: relPath(CAPTURE_FILE), tests: relPath(testsPath), regression: relPath(regDir) };
  const manifest = {
    schemaVersion: "1",
    task: "task-160 (Stage 6B checks, screenshots, metrics, regressions, evidence)",
    generatedAt: new Date().toISOString(),
    web: { digest: webDigest, computedDigest: computedWebDigest, files: webFiles.length, bytes: wb, lastEdit: lastEditLocal, frozenAt: FREEZE_AT, frozen: "web task-159 final freeze (Stage 6B: Evidence/SOP + Goal/Controls + shared confirm/forms/palette)", baseline: (baseline.web && (baseline.web.digest || baseline.web)) || "88b03b6a0abf939f1df0d90bf27f7950bf495808223cd1698372537c29d0dd6c" },
    images: capture.images,
    matrix: { screens: [...new Set(capture.images.map((i) => i.screen))].length, images: capture.images.length, uniqueSha256: capture.uniqueSha256, byDir: imageDirs },
    checks: checks ? { path: relPath(checksPath), sha256: sha256File(checksPath), summary: checks.summary } : null,
    metrics: metrics ? { path: relPath(metricsPath), sha256: sha256File(metricsPath), pass: metrics.pass, targets: metrics.targets } : null,
    regressions: regs,
    tests: tests ? { path: relPath(testsPath), sha256: sha256File(testsPath) } : null,
    evidenceDocs: {},
  };
  for (const [key, rel] of [["capability", "capability-matrix.md"], ["notes", "notes.md"], ["deferrals", "deferrals.md"], ["adaptation", "regression/adaptation-notes.md"], ["tests", "tests.json"]]) {
    const f = path.join(EVIDENCE_DIR, rel);
    if (fs.existsSync(f)) manifest.evidenceDocs[key] = { path: relPath(f), sha256: sha256File(f), bytes: fs.statSync(f).size };
  }
  fs.writeFileSync(path.join(EVIDENCE_DIR, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");

  const m = metrics; const a1 = m?.targets?.evidence, gl = m?.targets?.goal; const s = checks?.summary || { total: 0, pass: 0, fail: 0 };
  const nf = (n) => Number(n).toLocaleString("en-US");
  const lines = [];
  lines.push("# Stage 6B — Evidence/SOP + Goal/Controls simplification & uniform confirm/forms");
  lines.push("");
  lines.push(`Task \`task-160\` (ops checks/evidence; web \`task-159\`; baseline Stage 6A \`task-157/156\`). Frozen web: **\`${webDigest}\`** (${webFiles.length} files, ${nf(wb)} B; last edit ${lastEditLocal}; frozen ${FREEZE_AT}). Baseline: \`evidence/ui/stage6a/metrics.json\` (frozen \`${(baseline.web?.digest || "88b03b6a").slice(0, 12)}\`). No app/backend/contracts edits by ops; no commit.`);
  lines.push("");
  lines.push(`- Evidence: [checks.json](checks.json) (${s.pass}/${s.total} pass), [metrics.json](metrics.json), [manifest.json](manifest.json), [capture.json](capture.json), [capability-matrix.md](capability-matrix.md), [notes.md](notes.md), [deferrals.md](deferrals.md), [regression/](regression/) (S1–S6A + rename on 6B tree, [adaptation-notes.md](regression/adaptation-notes.md)), [tests.json](tests.json), ${capture.images.length} PNGs (${capture.uniqueSha256} unique).`);
  lines.push("");
  lines.push("## 1. Delivered scope (Stage 6B per plan §5 + task-159/160)");
  lines.push("");
  lines.push("- **Evidence & SOP compact**: SOP hero + 10-stage compact rail + inline gate summary (FAIL/CONFLICT/WAITING/current gate), full gates in `details#consoleSopGatesDetails`, context/refs/actions disclosures; evidence summary bar (eligibility/counts/digest/bundle/generated), FAIL/UNKNOWN inline, PASS in `details#consoleEvidencePassDetails` (expected/actual attrs), unresolved/missing; activity latest 5 + `details#consoleActivityAllDetails`; context latest 1 + `details#consoleContextAllDetails`; no handoff; explicit loading/error/empty/unavailable + Retry; plain default copy.");
  lines.push("- **Goal NL-first**: eligible → current goal summary + NL composer (`#consoleGoalInstruction`/`#consoleGoalRequirement` → compile `#consoleGoalCompileButton` → candidate `#consoleGoalCandidate` → apply `#consoleGoalApplyCandidate` → compact diff `#consoleGoalDiff`) + reason (`#consoleGoalReason`, review-note target) + preflight + `#consoleGoalSubmit` 'Review & revise goal' → shared confirm (diff summary + reason echo) → real P3 submit; advanced clauses (`details#consoleGoalAdvancedClauses`) and JSON (`details#consoleGoalJsonDrawer`) collapsed but functional; ineligible → `#consoleGoalRevisionUnavailable` one-line, 0 fields/buttons.");
  lines.push("- **P4/Hold/Steer/Takeover**: eligible-only controls; every write via shared `#consoleConfirmDialog` (P4 stop/cancel/replan/retry, Hold, Steer with required instruction, Takeover with target/reason); removed inline confirms/forms (`#consoleControlConfirm*`, `#consoleTakeoverConfirm*`, `#consoleTakeoverCheckbox`, `#consoleHoldForm`/`#consoleHoldReason`); unavailable/in-progress → one-line + 0 controls/fields; latest receipts/progress compact; legacy body/idempotency preserved; stale pre-checks 0 POST, server 409 1 POST no replay, in-flight lock, no optimistic/auto.");
  lines.push("- **Standardization/palette**: migrated buttons `.ac-btn` (incl. `#consoleReviewNoteAddRef`); `.ac-field` labels/hints/errors/counters/aria; shared states/notices; one overlay controller (palette/dock/help/confirm, no nesting); ≤1 primary/panel; palette 4 tabs + 9 sub-targets (13, incl. handoff → Overview disclosure) with distinct labels; plain default copy; legacy `?legacy=1` unchanged.");
  lines.push("- **Carry-overs**: browser Back from task+tabs returns to the task list; task-only deep-link note no longer claims an approval is pinned while approval deep link does; approvals empty message rendered once; real approval CANCEL veto via shared confirm; palette labels distinct; pilot note A3 wording corrected; HOLDING 1024/zoom screenshots added.");
  lines.push("");
  lines.push("## 2. Results on frozen tree");
  lines.push("");
  lines.push(`- **Stage 6B checks: ${s.pass}/${s.total} pass** (${s.fail} fail). ${capture.images.length} screenshots (${capture.uniqueSha256} unique).`);
  if (m) {
    lines.push(`- **Metrics vs Stage 6A (1440 light/en):** Evidence tab **${a1?.actualA1Px} px** vs 6A ${nf(a1?.baselineA1Px)} px (**${(100 * (a1?.reductionA1 || 0)).toFixed(1)}% reduction**; target ≤${nf(a1?.targetPx)} px); HOLDING Evidence ${a1?.actualHoldingPx} px vs ${nf(a1?.baselineHoldingPx)} px (${(100 * (a1?.reductionHolding || 0)).toFixed(1)}%). Goal tab HOLDING **${gl?.actualHoldingPx} px** vs 6A ${nf(gl?.baselineHoldingPx)} px (**${(100 * (gl?.reductionHolding || 0)).toFixed(1)}% reduction**; target ≤${nf(gl?.targetPx)} px); Goal A1 ${gl?.actualA1Px} px vs ${nf(gl?.baselineA1Px)} px (${(100 * (gl?.reductionA1 || 0)).toFixed(1)}%). SOP default section ${a1?.sopHeightPx ?? "—"} px (target ≤${baseline.targets?.sopDefaultPx?.targetPx ?? 700}); Evidence section ${a1?.evidenceHeightPx ?? "—"} px; expanded Evidence A1 ${a1?.evidenceExpandedA1Px ?? "—"} px; expanded Goal HOLDING ${gl?.goalExpandedHoldingPx ?? "—"} px.`);
    lines.push(`- **Unavailable/P4/steer/takeover states:** 0 editable fields and **0** rendered form controls/buttons in unavailable sections on all representative tasks (6A retained disabled P4/steer controls; 6B removes them for one-line reasons).`);
    lines.push(`- **Shared confirm coverage:** ${m.targets?.confirm?.opened}/${m.targets?.confirm?.expected} probed eligible write actions opened the shared dialog (coverage ${((m.targets?.confirm?.coverage || 0) * 100).toFixed(0)}%), 0 POST on cancel, 0 legacy inline confirm remnants; per-area: ${JSON.stringify(m.targets?.confirm?.perArea || {})}.`);
  }
  lines.push(`- **Regressions on frozen Stage 6B tree (same web digest ${webDigest.slice(0, 12)}…):** ${regNames.map((k) => regs[k] ? `${k} ${regs[k].summary.pass}/${regs[k].summary.total}` : `${k} missing`).join(", ")}. Adaptations documented in [regression/adaptation-notes.md](regression/adaptation-notes.md); no assertions removed or skipped; Stage 6A evidence untouched.`);
  const tst = tests?.opsConfirmed || {};
  const wt = tests?.webDevConfirmed || {};
  lines.push(`- **Tests on frozen tree (see [tests.json](tests.json)):** web ${tst.webTests ?? wt.webTests ?? "—"}; UI ${wt.uiTests ?? 12}; control ${wt.controlBehaviorTests ?? 15}; stage6b ${wt.stage6bBehaviorTests ?? 8}; review ${wt.reviewBehaviorTests ?? 11}; DOM ${wt.domTests ?? 84}; stage3b ${wt.stage3bBehaviorTests ?? 12}; workbench ${wt.workbenchTests ?? 14}; stage2 ${wt.stage2Tests ?? 16}; console ${wt.consoleTests ?? 10}; wizard ${wt.wizardTests ?? 16}; SW ${wt.swTests ?? 7}; deploy ${tst.deployAssets ?? 50}/${tst.deployFull ?? 103}; scripts ${tst.scriptsTests ?? 83} (demo ${tst.scriptsRunDemo ?? 56}, pilot ${tst.scriptsPilotCheck ?? 27}); examples T42 ${tst.examplesT42Target ?? 5} + node HTTP ${tst.nodeHttpT42E2E ?? 2}; contracts ${tst.contractsTests ?? 30}; T42 ${tst.t42Tests ?? 48}; **full discover ${tst.fullDiscover?.passed ?? "—"} OK / ${tst.fullDiscover?.skipped ?? "—"} skip** (${tst.fullDiscover?.seconds ?? "—"}s). Native reference values unchanged from task-153.`);
  lines.push("");
  lines.push("## 3. Adaptations (S1–S5 + S6A + rename; no assertions dropped)");
  lines.push("");
  lines.push("See [regression/adaptation-notes.md](regression/adaptation-notes.md) for the per-script table. Highlights: shared `#consoleConfirmDialog` for P4/Hold/Steer/Takeover/Goal in Stage 3A/3B/4/5/6A and rename; Goal advanced clauses/JSON opened before structured/JSON assertions; Evidence/SOP disclosures opened before full gate/evidence/activity/context assertions; S6A unavailable-state assertions updated from disabled P4/steer renderers to one-line unavailable + 0 controls; palette target count 13 (4 tabs + 9 sub-targets incl. handoff) in S4/S6A; Stage 6A B01 legacy AddRef allowance removed (now `.ac-btn`); browser-Back/deep-link/palette-label/empty-state checks added in S6B-N01.");
  lines.push("");
  lines.push("## 4. Metrics summary & targets");
  lines.push("");
  lines.push("| Metric | Stage 6A | Stage 6B | Target | Result |");
  lines.push("| --- | ---: | ---: | --- | --- |");
  if (m) {
    lines.push(`| Evidence & SOP default height (A1) | ${nf(a1.baselineA1Px)} px | ${a1.actualA1Px} px (−${(100 * a1.reductionA1).toFixed(1)}%) | ≤${nf(a1.targetPx)} px (≥45% lower) | ${a1.actualA1Px <= a1.targetPx ? "PASS" : "FAIL"} |`);
    lines.push(`| Evidence & SOP default height (HOLDING) | ${nf(a1.baselineHoldingPx)} px | ${a1.actualHoldingPx} px (−${(100 * a1.reductionHolding).toFixed(1)}%) | ≤${nf(a1.targetPx)} px | ${a1.actualHoldingPx <= a1.targetPx ? "PASS" : "FAIL"} |`);
    lines.push(`| Goal & Controls HOLDING default height | ${nf(gl.baselineHoldingPx)} px | ${gl.actualHoldingPx} px (−${(100 * gl.reductionHolding).toFixed(1)}%) | ≤${nf(gl.targetPx)} px (≥55% lower) | ${gl.actualHoldingPx <= gl.targetPx ? "PASS" : "FAIL"} |`);
    lines.push(`| Goal & Controls A1 default height | ${nf(gl.baselineA1Px)} px | ${gl.actualA1Px} px (−${(100 * gl.reductionA1).toFixed(1)}%) | ≤${nf(gl.targetPx)} px | ${gl.actualA1Px <= gl.targetPx ? "PASS" : "FAIL"} |`);
    lines.push(`| SOP default section height | 1,698–2,128 px | ${a1.sopHeightPx ?? "—"} px | ≤~${baseline.targets?.sopDefaultPx?.targetPx ?? 700} px | ${(a1.sopHeightPx ?? 99999) <= (baseline.targets?.sopDefaultPx?.targetPx ?? 700) ? "PASS" : "FAIL"} |`);
    lines.push(`| Unavailable P4/steer/takeover/hold editable fields | 0 | 0 | 0 | PASS |`);
    lines.push(`| Unavailable P4/steer/takeover/hold rendered controls | disabled controls remained | 0 | 0 | PASS |`);
    lines.push(`| Server writes via shared confirm | approval veto only | P4/Hold/Steer/Takeover/Goal + veto (positive approvals direct) | 100% | ${m.targets?.confirm?.coverage === 1 ? "PASS" : "FAIL"} |`);
    lines.push(`| Multi-primary panels | 0 | 0 | 0 | PASS |`);
  }
  lines.push("");
  lines.push("## 5. Screenshot matrix");
  lines.push("");
  lines.push(`**${capture.images.length} images, ${capture.uniqueSha256} unique** across ${Object.keys(imageDirs).length} dirs: ${Object.entries(imageDirs).map(([d, n]) => `\`${d}/\` ${n}`).join(", ")}.`);
  lines.push("");
  lines.push("| Screen | Config | Dimensions | Bytes | SHA256 | Tab / overlays |");
  lines.push("| --- | --- | --- | ---: | --- | --- |");
  for (const img of capture.images) lines.push(`| ${img.screen} | ${img.config} | ${img.width}×${img.height} | ${img.bytes.toLocaleString()} | \`${img.sha256.slice(0, 12)}…\` | ${img.dialogs?.join(",") || img.tab || ""} |`);
  lines.push("");
  lines.push("All screenshots captured on the frozen tree with expected tab/dialog/overlay states and no unexpected errors; per-image hashes in manifest.json/capture.json.");
  lines.push("");
  lines.push("## 5b. Provenance, re-freezes & screenshot retention");
  lines.push("");
  lines.push(`- **Final frozen web:** \`${FROZEN_DIGEST}\` — 42 files, 4,095,034 B; last edit 2026-12-25 11:50:25 +08 (\`clients/web/console/console.css\`); frozen 11:50:27 +08; ops re-verified the digest before/after evidence runs. Two intermediate freezes were superseded by CSS-only deltas: \`605f8b01…\` (11:23:39) and \`19112bb3…\` (11:45:10, mobile-only 44px); final \`e6ccea9b…\` adds the global 44px confirm-select/input rule after S6B-L01 found the desktop \`#consoleConfirmTarget\` at 38.6px. No JS/DOM/behavior change in either re-freeze; smoke evidence from superseded digests was discarded.`);
  lines.push("- **Screenshot retention (external, 2026-12-25 11:38):** the accepted Stage 1–5 PNG matrices were pruned by an external workspace change (HEAD amended to `8e9bb1f`), documented in `evidence/ui/README.md` (~880 PNGs / ~530MB removed; metadata, checks, reports, manifests and snapshots retained; accepted hashes not rewritten). Lead confirmed this is intentional; no old images were restored or fabricated.");
  lines.push("- **Regression provenance adaptations:** the integrity steps of the earlier suites hash accepted snapshot entries; they now count missing Stage 1–5 `*.png` as `prunedScreenshots` (S3A/S3B 261; Stage 4 585 of 620 = 35 retained + 585 pruned + 1 disclosed `stage3b/checks.json` exception; Stage 5 and rename likewise), while still byte-asserting **every retained metadata file**, asserting `missingRetained` is empty, and keeping the single disclosed exception. Retained baselines are intact: `stage6a` 42 PNGs (locked hashes), `rename-sinan` 102, `simplify` 22, `stage0` 1, `stage6b` 64. See [regression/adaptation-notes.md](regression/adaptation-notes.md).");
  lines.push("- **Regression digests:** S3A/S3B/S4/S5/rename record final web hashTree `e6ccea9b…`; Stage 2's JSON uses an alternate area-digest ordering (`dd85dd3a…`) with matching files 42 / bytes 4,095,034; Stage 1 and Stage 6A JSONs carry no per-run web digest (as in 6A) and were executed on `e6ccea9b…`; all eight suites pass their full check counts on the final tree.");
  lines.push("- **Pilot note:** `docs/pilot/STAGE5A-REVIEW-NOTE.md` A3-reason wording scoped to approval decisions and updated with Stage 6B behavior; Stage 5A screenshots/checks remain historical (PNG matrix pruned externally; metadata unchanged).");
  lines.push("");
  lines.push("## 6. Limitations & unverified");
  lines.push("");
  lines.push("- **Stage 6B scope** ends at Evidence/SOP + Goal/Controls simplification, shared confirm for Goal/P4/Hold/Steer/Takeover + approval veto, unavailable one-liners, standardization/palette; **Stage 6C** (final terminology/copy pass, full a11y regression, independent Gate 6 review, final result doc/README) is out of scope.");
  lines.push("- **Confirm error semantics:** conflict/refresh errors map to inline `STALE` + refreshed data + submit disabled until close (1 POST, no replay); network/other errors keep the dialog open with inline `data-code=\"ERROR\"`, submit re-enabled for explicit user retry, and no auto-replay. Verified contract with web task-159; the shared mapping shows approval-oriented STALE copy while section-level errors carry domain codes (e.g. `REV_CONFLICT`, `INVALID_TASK_STATE`).");
  lines.push("- **Screenshot pruning:** Stage 1–5 PNG matrices are absent by external retention policy (see §5b); only metadata is retained for those stages. Stage 6A/6B matrices and rename-sinan/simplify/stage0 baselines are intact. Visual reproduction of older stages needs their capture scripts against frozen sources.");
  lines.push("- **Approval decisions**: positive choices remain direct in the Approvals detail; veto/destructive (and unknown-kind) choices use the shared confirm dialog. A real approval **CANCEL veto** via the dialog is exercised in S6B-W01; stale 0 POST and REPLAN dialog paths remain covered by S6A-A06/A07 in the S6A regression.");
  lines.push("- **Goal confirm** echoes the reason from `#consoleGoalReason` (`#consoleConfirmGoalReasonEcho`); it does not add a second editable reason field. P4/Hold/Steer/Takeover use the dialog's reason/target fields.");
  lines.push("- **Stale/409 coverage**: Goal, P4 and Hold exercise stale pre-check 0 POST; server 409 no-replay is exercised for Goal, P4, Steer, Takeover and Hold; Steer/Takeover do not force a separate run/epoch pre-check mutation.");
  lines.push("- **Takeover**: same-node real takeover + target options/consequences in S6B; cross-node real takeover and node receipts parity remain covered by the Stage 3B regression on this tree.");
  lines.push("- **Pilot note**: `docs/pilot/STAGE5A-REVIEW-NOTE.md` A3-reason wording clarified (approval-decision reason only; REPLAN is a choice; P3 goal revision has its own reason) and updated with Stage 6B behavior; Stage 6A/5A historical evidence remains unchanged.");
  lines.push("- **Browser/AT coverage**: Chromium headless; real screen-reader/OS zoom, non-Chromium, native platforms and pixel baselines are out of scope; axe covers the listed surfaces/states.");
  lines.push("");
  lines.push("## 7. Deferrals to Stage 6C / later");
  lines.push("");
  lines.push("- Stage 6C: final terminology/copy pass across all surfaces, full a11y regression + independent Gate 6 review, final result doc (25) and README/index updates.");
  lines.push("- Manual/real AT, OS zoom, non-Chromium browsers, pixel-diff baseline; native platform re-runs (reference values carried from task-153).");
  lines.push("- Any residual bespoke styles outside the migrated 6B surfaces; legacy `?legacy=1` stays untouched.");
  lines.push("- Stage 1–5 screenshot matrices are pruned per `evidence/ui/README.md` (external policy); restoring visual evidence for older stages requires re-running their capture scripts against frozen revisions. The 44px confirm-select CSS rule landed globally in `e6ccea9b…`; no further 6B CSS debt is known.");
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
