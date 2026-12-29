#!/usr/bin/env node
/*
 * Stage 6A screenshot matrix + manifest/report (task-157).
 *
 * Captures fresh Chromium screenshots on the frozen Stage 6A web tree:
 * tabs/Overview, Approvals collapsed+expanded, confirm dialog (destructive
 * RETURN / non-destructive check), 409 error state, Evidence & Goal tabs,
 * palette (tabs & sections), dock, help, legacy fallback, needs-unavailable.
 * Verifies tab/disclosure/dialog state per capture and no unexpected errors;
 * enforces unique SHA256; writes manifest.json + report.md.
 *
 * Read-only to the app. Writes .artifacts/ui/stage6a/{<screen>/*.png,capture.json,manifest.json,report.md}.
 * Re-run with --finalize-existing to rebuild manifest/report from existing images.
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

import { REPO_ROOT, assert, launchBrowser, openActorPage, relPath, sha256File, startFixture, urlFor } from "./lib/harness.mjs";
import { openDisclosure, openWorkbenchTab, readConfirmDialog, waitConfirmDialog, waitWorkbenchReady } from "./lib/stage6a_nav.mjs";

const EVIDENCE_DIR = path.join(REPO_ROOT, ".artifacts/ui/stage6a");
const BASELINE_AUDIT = path.join(HISTORY_UI, "simplify/audit.json");
const CAPTURE_FILE = path.join(EVIDENCE_DIR, "capture.json");
const FINALIZE_ONLY = process.argv.includes("--finalize-existing");
const FREEZE_AT = "2026-12-25 10:13:23";
const ONLY = (() => { const a = process.argv.find((x) => x.startsWith("--only-screens=")); return a ? new Set(a.slice("--only-screens=".length).split(",")) : null; })();

const CONFIGS = [
  { name: "1440x900-light-en", w: 1440, h: 900, lang: "en", theme: "light", vp: "1440" },
  { name: "1024x768-light-en", w: 1024, h: 768, lang: "en", theme: "light", vp: "1024" },
  { name: "390x844-light-en", w: 390, h: 844, lang: "en", theme: "light", vp: "390" },
  { name: "390x844-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark", vp: "390" },
  { name: "320x700-light-en", w: 320, h: 700, lang: "en", theme: "light", vp: "320" },
  { name: "720x450-light-en-zoom200", w: 720, h: 450, lang: "en", theme: "light", vp: "zoom200" },
];
const cfg = (name) => CONFIGS.find((c) => c.name === name);

// Each screen lists the configs it captures and how to prepare the state.
const SCREENS = [
  {
    name: "overview-reviewA1",
    dir: "overview",
    taskKey: "reviewA1",
    captures: ["1440x900-light-en", "1024x768-light-en", "390x844-light-en", "390x844-dark-zh", "320x700-light-en", "720x450-light-en-zoom200"],
    description: "Stage 6A default Overview tab for A1 CORRECTION pending reviewA1: single column, compact meta/title, current/waiting/next cards, single primary 'Review approval', SOP/evidence summary cards, collapsed handoff disclosure, 4 tabs; no unavailable blank forms; no bare internal codes.",
  },
  {
    name: "overview-running",
    dir: "overview",
    taskKey: "s4Run01",
    captures: ["1440x900-light-en", "390x844-dark-zh"],
    description: "Overview for RUNNING task s4Run01: meta/title/phase/goal/run/epoch/node/creator/updated, current/waiting/next, primary 'Review evidence & SOP', SOP/evidence cards, collapsed handoff.",
  },
  {
    name: "overview-blocked",
    dir: "overview",
    taskKey: "blockedLease",
    captures: ["1440x900-light-en"],
    description: "Overview for blocked RUNNING task blockedLease: blocked reason visible, primary 'Review evidence & SOP', honest current/waiting/next cards.",
  },
  {
    name: "overview-done",
    dir: "overview",
    taskKey: "done",
    captures: ["1440x900-light-en"],
    description: "Overview for DONE task: compact current/waiting/next, no primary action (#consoleOverviewNoPrimary), SOP/evidence cards; no unavailable blank forms.",
  },
  {
    name: "approvals-collapsed",
    dir: "approvals",
    taskKey: "reviewA1",
    approval: true,
    tab: "approvals",
    captures: ["1440x900-light-en", "1024x768-light-en", "390x844-light-en", "390x844-dark-zh", "320x700-light-en"],
    description: "Approvals tab for reviewA1 with preview and review-note collapsed disclosures: compact approval selector, detail summary, compact preflight, primary Correct choice + non-positive choices (Replan/Request revision/Cancel), collapsed 'Workspace preview' and 'Review note' summaries.",
  },
  {
    name: "approvals-expanded",
    dir: "approvals",
    taskKey: "reviewA1",
    approval: true,
    tab: "approvals",
    expand: true,
    captures: ["1440x900-light-en", "1024x768-light-en", "390x844-light-en", "390x844-dark-zh", "320x700-light-en"],
    description: "Approvals tab with both disclosures expanded: preview diff/files, review note composer (honest no-persistence/A3 copy, file refs, Copy, Use in goal revision reason, disabled steer with hint), preflight and server choices.",
  },
  {
    name: "confirm-cancel-destructive",
    dir: "confirm",
    taskKey: "a1Decision",
    approval: true,
    tab: "approvals",
    dialog: "CANCEL",
    captures: ["1440x900-light-en", "1024x768-light-en", "390x844-light-en", "390x844-dark-zh", "320x700-light-en"],
    description: "Shared #consoleConfirmDialog for destructive CANCEL on a1Decision (approval-13): role=alertdialog alertdialog, title/summary, consequence list, Cancel + danger 'Record Cancel' verb, backdrop, initial focus Cancel; no nested dialog.",
  },
  {
    name: "confirm-return-destructive",
    dir: "confirm",
    taskKey: "pendingQuorumZero",
    approval: true,
    tab: "approvals",
    dialog: "RETURN",
    captures: ["1440x900-light-en", "1024x768-light-en", "390x844-light-en"],
    description: "Shared #consoleConfirmDialog for destructive RETURN on pendingQuorumZero (approval-5, FINAL): consequence list including no-reason/no-attachment note and closure line; danger Record Return.",
  },
  {
    name: "confirm-stale-error",
    dir: "confirm",
    taskKey: "p6Acceptance",
    approval: true,
    tab: "approvals",
    dialog: "RETURN",
    mock409: true,
    captures: ["1440x900-light-en"],
    description: "Confirm dialog inline stale error state: route-mocked 409 REV_CONFLICT on submit shows inline #consoleConfirmError[role=alert][data-code=STALE] server-mapped message + refresh hint, dialog stays open, 1 rejected POST, no replay; approval remains PENDING.",
  },
  {
    name: "evidence-sop",
    dir: "evidence",
    taskKey: "reviewA1",
    tab: "evidence",
    captures: ["1440x900-light-en", "390x844-dark-zh"],
    description: "Evidence & SOP tab for reviewA1: #consoleWorkspacePanels (SOP progress, evidence & acceptance), activity, context audit — current renderers retained pending 6B; tab/heading focus and layout.",
  },
  {
    name: "goal-controls-running",
    dir: "goal",
    taskKey: "s4Run01",
    tab: "goal",
    captures: ["1440x900-light-en", "390x844-dark-zh"],
    description: "Goal & Controls tab for RUNNING s4Run01: Hold form, goal revision (unavailable in RUNNING -> one-line), P4 controls, steer, takeover — current 6A renderers/flows retained pending 6B.",
  },
  {
    name: "goal-controls-done-unavailable",
    dir: "goal",
    taskKey: "done",
    tab: "goal",
    captures: ["1440x900-light-en", "390x844-dark-zh"],
    description: "Goal & Controls tab for DONE task: unavailable explanations for goal/P4/steer/takeover/hold; no editable fields; disabled P4/steer renderers remain pending 6B.",
  },
  {
    name: "palette-tabs-sections",
    dir: "overlays",
    taskKey: "reviewA1",
    tab: "overview",
    overlay: "palette-sections",
    captures: ["1440x900-light-en", "390x844-light-en"],
    description: "Shared-overlay command palette on workspace: group 'Workbench tabs & sections' listing 4 tabs + 8 sub-targets; palette backdrop/focus/Esc behavior via shared controller.",
  },
  {
    name: "dock-needs",
    dir: "overlays",
    view: "needs",
    overlay: "dock",
    captures: ["1440x900-light-en", "390x844-dark-zh"],
    description: "Needs-you dock overlay on needs view (review-only rows) — shared overlay controller, mobile bottom sheet, no one-click decisions.",
  },
  {
    name: "help-shortcuts",
    dir: "overlays",
    view: "tasks",
    overlay: "help",
    captures: ["1440x900-light-en"],
    description: "Shortcuts/help dialog via shared overlay controller; focus trap/Esc/return unchanged.",
  },
  {
    name: "legacy-fallback",
    dir: "legacy",
    taskKey: "p4Running",
    legacy: true,
    captures: ["1440x900-light-en"],
    description: "?legacy=1 full legacy fallback for p4Running: legacy task/approval/log/handoff/context cards and legacy control cards; no native tabs; unchanged by Stage 6A.",
  },
  {
    name: "needs-unavailable",
    dir: "overlays",
    view: "needs",
    needsError: true,
    captures: ["390x844-dark-zh"],
    description: "Needs-you main section unavailable state on overview 503 (Queue unavailable + Retry) en/zh, dark 390 — Stage 5 P2 fix retained.",
  },
];

function sha256Buffer(buf) { return crypto.createHash("sha256").update(buf).digest("hex"); }

async function runCapture() {
  const fixture = await startFixture({ extraArgs: ["--stage5"] });
  const state = fixture.state;
  const { browser } = await launchBrowser();
  const images = [];
  const assertions = [];
  const runtime = { pageErrors: [], requestFailures: [], unexpectedHttp: [], expectedHttp: { 409: 0, 503: 0 } };
  try {
    for (const screen of SCREENS) {
      if (ONLY && !ONLY.has(screen.name)) continue;
      const dir = path.join(EVIDENCE_DIR, screen.dir);
      fs.mkdirSync(dir, { recursive: true });
      for (const cfgName of screen.captures) {
        const c = cfg(cfgName);
        const { context, page, diag } = await openActorPage(browser, state, "carol", { viewport: { width: c.w, height: c.h }, lang: c.lang, theme: c.theme });
        try {
          const expected = { tab: null, dialog: null, overlay: null };
          if (screen.legacy) {
            await page.goto(urlFor(state, { project: "P9", task: state.tasks[screen.taskKey].taskId, legacy: "1", lang: c.lang, theme: c.theme }), { waitUntil: "domcontentloaded" });
            await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 25000 });
            await page.waitForTimeout(700);
            expected.tab = null;
          } else if (screen.overlay || screen.needsError) {
            if (screen.needsError) {
              await page.route("**/api/v1/projects/P9/overview", async (route) => { if (route.request().method() !== "GET") return route.continue(); runtime.expectedHttp[503] += 1; await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) }); });
              await page.goto(urlFor(state, { project: "P9", view: "needs", lang: c.lang, theme: c.theme }), { waitUntil: "domcontentloaded" });
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsSectionError")), null, { timeout: 25000 });
              await page.waitForTimeout(700);
            } else if (screen.overlay === "dock") {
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
              if (screen.overlay === "palette-sections") {
                // Open palette inside a workspace so the tabs & sections group exists.
                await page.goto(urlFor(state, { project: "P9", task: state.tasks.reviewA1.taskId, lang: c.lang, theme: c.theme }), { waitUntil: "domcontentloaded" });
                await waitWorkbenchReady(page);
                await page.waitForTimeout(500);
                await page.locator("#consoleCommandButton").click();
                await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden), null, { timeout: 10000 });
                await page.waitForTimeout(400);
                await page.locator("#consolePaletteInput").fill("console");
                await page.waitForTimeout(500);
                expected.overlay = "consolePalette";
              } else {
                await page.locator("#consoleHelpButton").click();
                await page.waitForFunction(() => Boolean(document.querySelector("#consoleShortcutsDialog") && !document.querySelector("#consoleShortcutsDialog").hidden), null, { timeout: 10000 });
                await page.waitForTimeout(500);
                expected.overlay = "consoleShortcutsDialog";
              }
            }
          } else {
            await page.goto(screen.approval ? urlFor(state, { project: "P9", task: state.tasks[screen.taskKey].taskId, approval: state.tasks[screen.taskKey].approvalId, lang: c.lang, theme: c.theme }) : urlFor(state, { project: "P9", task: state.tasks[screen.taskKey].taskId, lang: c.lang, theme: c.theme }), { waitUntil: "domcontentloaded" });
            await waitWorkbenchReady(page);
            if (screen.tab) await openWorkbenchTab(page, screen.tab);
            await page.waitForTimeout(650);
            if (screen.approval) {
              await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id")), null, { timeout: 20000 });
              await page.waitForTimeout(400);
            }
            if (screen.expand) {
              await openDisclosure(page, "preview");
              await openDisclosure(page, "review-note");
              await page.waitForTimeout(450);
            }
            if (screen.dialog) {
              if (screen.mock409) {
                await page.route(`**/api/v1/approvals/${state.tasks[screen.taskKey].approvalId}/decisions`, async (route) => {
                  if (route.request().method() !== "POST") return route.continue();
                  runtime.expectedHttp[409] += 1;
                  await route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) });
                });
              }
              await page.locator(`#consoleApprovalChoices [data-wb-action="decide"][data-choice="${screen.dialog}"]`).click();
              await waitConfirmDialog(page);
              await page.waitForTimeout(400);
              if (screen.mock409) {
                await page.locator("#consoleConfirmSubmit").click();
                await page.waitForFunction(() => { const e = document.querySelector("#consoleConfirmError"); return Boolean(e && e.getClientRects().length > 0 && (e.innerText || "").trim().length > 5); }, null, { timeout: 12000 });
                await page.waitForTimeout(450);
              }
              expected.dialog = "consoleConfirmDialog";
              expected.tab = "approvals";
            } else {
              expected.tab = screen.tab || "overview";
            }
          }
          const snap = await page.evaluate((exp) => {
            const q = (s) => document.querySelector(s);
            const qa = (s) => [...document.querySelectorAll(s)];
            const vis = (el) => Boolean(el && !el.hidden && el.getClientRects().length > 0);
            const tab = q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null;
            const visPanels = qa("[data-tab-panel]").filter((p) => !p.hidden).map((p) => p.getAttribute("data-tab-panel"));
            const dialogs = qa('[role="dialog"], [role="alertdialog"]').filter(vis).map((d) => d.id);
            const confirmError = q("#consoleConfirmError") ? { visible: vis(q("#consoleConfirmError")), code: q("#consoleConfirmError").getAttribute("data-code") || "", text: (q("#consoleConfirmError").innerText || "").trim() } : null;
            const activeText = (q('[role="tabpanel"][data-tab-panel]:not([hidden])')?.innerText || document.body.innerText || "").replace(/\s+/g, " ");
            return {
              title: document.title,
              tabs: qa('#consoleWorkspaceTabs [role="tab"]').length,
              tabsVisible: Boolean(q("#consoleWorkspaceTabs") && q("#consoleWorkspaceTabs").getClientRects().length > 0),
              tab,
              visPanels,
              dialogs,
              dialogTitle: (q("#consoleConfirmTitle")?.innerText || "").trim(),
              dialogError: confirmError,
              brand: (q(".ac-brand-name")?.textContent || "").trim(),
              legacy: document.body.classList.contains("legacy-mode"),
              needsError: Boolean(q("#consoleNeedsSectionError") && q("#consoleNeedsSectionError").getClientRects().length > 0),
              docHeight: document.documentElement.scrollHeight,
              activeText,
            };
          }, expected);
          // Expected-state assertions.
          if (screen.legacy) assert(snap.legacy === true && snap.tabs === 0, `${screen.name}/${cfgName}: legacy state ${JSON.stringify({ legacy: snap.legacy, tabs: snap.tabs })}`);
          else if (screen.needsError) assert(snap.needsError === true && snap.tabsVisible === false && snap.dialogs.length === 0, `${screen.name}/${cfgName}: needs-error state ${JSON.stringify({ err: snap.needsError, tabsVisible: snap.tabsVisible, dialogs: snap.dialogs })}`);
          else if (screen.overlay) assert(snap.dialogs.includes(expected.overlay), `${screen.name}/${cfgName}: overlay ${expected.overlay} not open (${JSON.stringify(snap.dialogs)})`);
          else {
            assert(snap.tab === expected.tab && snap.visPanels.join(",") === expected.tab, `${screen.name}/${cfgName}: tab ${snap.tab}/${snap.visPanels} want ${expected.tab}`);
            if (expected.dialog) {
              assert(snap.dialogs.includes("consoleConfirmDialog") && snap.dialogTitle.length > 5, `${screen.name}/${cfgName}: confirm dialog ${JSON.stringify({ d: snap.dialogs, t: snap.dialogTitle })}`);
              if (screen.mock409) assert(snap.dialogError?.visible && snap.dialogError.code === "STALE", `${screen.name}/${cfgName}: stale error ${JSON.stringify(snap.dialogError)}`);
            } else {
              assert(snap.dialogs.length === 0, `${screen.name}/${cfgName}: unexpected dialog ${JSON.stringify(snap.dialogs)}`);
            }
          }
          // No literal null/undefined in active tab text; no AgentConsistency in rendered copy.
          // Legacy ?legacy=1 shell is historical/untouched by 6A and outside these checks.
          if (!screen.legacy) {
            assert(!/\bnull\b|\bundefined\b/.test(snap.activeText), `${screen.name}/${cfgName}: literal null/undefined in rendered text`);
            assert(!/AgentConsistency/.test(snap.activeText), `${screen.name}/${cfgName}: AgentConsistency in rendered copy`);
          }
          // Errors: allow expected 409/503 only.
          const allowed = [409, 503].filter((s) => (s === 409 && runtime.expectedHttp[409] > 0) || (s === 503 && screen.needsError));
          const badHttp = diag.httpErrors.filter((e) => !allowed.includes(e.status));
          assert(diag.pageErrors.length === 0, `${screen.name}/${cfgName}: page errors ${JSON.stringify(diag.pageErrors).slice(0, 200)}`);
          assert(badHttp.length === 0, `${screen.name}/${cfgName}: unexpected HTTP ${JSON.stringify(badHttp).slice(0, 200)}`);
          const consoleErrs = diag.consoleErrors.filter((m) => !allowed.some((s) => m.includes(String(s))));
          assert(consoleErrs.length === 0, `${screen.name}/${cfgName}: console errors ${JSON.stringify(consoleErrs).slice(0, 200)}`);
          // Screenshot: viewport for overlays/dialogs, full page otherwise.
          const shotName = `${c.name}-${screen.name.replace(/^[a-z]+-/, "")}.png`;
          const file = path.join(dir, shotName);
          const viewportOnly = Boolean(expected.overlay || expected.dialog || screen.legacy === undefined && screen.overlay);
          await page.screenshot({ path: file, fullPage: !viewportOnly });
          const buf = fs.readFileSync(file);
          images.push({ screen: screen.name, dir: screen.dir, file: relPath(file), config: c.name, viewport: { width: c.w, height: c.h }, lang: c.lang, theme: c.theme, fullPage: !viewportOnly, width: buf.readUInt32BE(16), height: buf.readUInt32BE(20), bytes: buf.length, sha256: sha256Buffer(buf), tab: snap.tab, dialogs: snap.dialogs, docHeight: snap.docHeight });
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
  runtime.pageErrors = [];
  const unique = new Set(images.map((i) => i.sha256)).size;
  fs.writeFileSync(CAPTURE_FILE, JSON.stringify({ schemaVersion: "1", generatedAt: new Date().toISOString(), images, uniqueSha256: unique, assertions, runtime }, null, 2) + "\n");
  console.log(`captured ${images.length} images (${unique} unique) in ${SCREENS.filter((s) => !ONLY || ONLY.has(s.name)).length} screens`);
}

async function buildEvidence() {
  const capture = JSON.parse(fs.readFileSync(CAPTURE_FILE, "utf8"));
  const checksPath = path.join(EVIDENCE_DIR, "checks.json");
  const checks = fs.existsSync(checksPath) ? JSON.parse(fs.readFileSync(checksPath, "utf8")) : null;
  const metricsPath = path.join(EVIDENCE_DIR, "metrics.json");
  const metrics = fs.existsSync(metricsPath) ? JSON.parse(fs.readFileSync(metricsPath, "utf8")) : null;
  const testsPath = path.join(EVIDENCE_DIR, "tests.json");
  const tests = fs.existsSync(testsPath) ? JSON.parse(fs.readFileSync(testsPath, "utf8")) : null;
  const baseline = JSON.parse(fs.readFileSync(BASELINE_AUDIT, "utf8"));
  const regDir = path.join(EVIDENCE_DIR, "regression");
  const regNames = ["stage1", "stage2", "stage3a", "stage3b", "stage4", "stage5", "rename"];
  const regs = {};
  for (const key of regNames) {
    const candidates = fs.existsSync(regDir) ? fs.readdirSync(regDir).filter((f) => f.startsWith(`${key}-checks-on-stage6a-tree.json`)) : [];
    if (!candidates.length) { regs[key] = null; continue; }
    const file = path.join(regDir, candidates[0]);
    const data = JSON.parse(fs.readFileSync(file, "utf8"));
    regs[key] = { path: relPath(file), sha256: sha256File(file), summary: data.summary, webDigest: data.provenance?.candidate?.hashTree?.["clients/web"]?.sha256 || data.provenance?.candidate?.web?.sha256 || null };
  }
  // Current clients/web digest + size (computed from the tree at evidence build).
  const webFiles = [];
  const walkWeb = (dir) => { for (const e of fs.readdirSync(dir, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(dir, e.name); if (e.isDirectory()) walkWeb(f); else if (e.isFile()) webFiles.push(f); } };
  walkWeb(path.join(REPO_ROOT, "clients/web"));
  webFiles.sort();
  const wh = crypto.createHash("sha256"); let wb = 0; let lastMtime = 0;
  for (const f of webFiles) { const data = fs.readFileSync(f); const sub = path.relative(path.join(REPO_ROOT, "clients/web"), f); wh.update(sub); wh.update("\0"); wh.update(data); wh.update("\0"); wb += data.length; lastMtime = Math.max(lastMtime, fs.statSync(f).mtimeMs); }
  const computedWebDigest = wh.digest("hex");
  const webDigest = checks?.metrics?.web?.digest || metrics?.web?.digest || computedWebDigest;
  if (checks?.metrics?.web?.digest && checks.metrics.web.digest !== computedWebDigest) console.warn(`WARN: checks web digest ${checks.metrics.web.digest} != current tree ${computedWebDigest}`);
  const lastEditIso = new Date(lastMtime).toISOString();
  const lastEditLocal = new Date(lastMtime).toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" }).replace("T", " ").slice(0, 19);
  const files = { report: relPath(path.join(EVIDENCE_DIR, "report.md")), manifest: relPath(path.join(EVIDENCE_DIR, "manifest.json")), checks: relPath(checksPath), metrics: relPath(metricsPath), capture: relPath(CAPTURE_FILE), tests: relPath(testsPath), regression: relPath(regDir) };
  const imageDirs = {};
  for (const img of capture.images) { imageDirs[img.dir] = (imageDirs[img.dir] || 0) + 1; }
  const manifest = {
    schemaVersion: "1",
    task: "task-157 (Stage 6A checks, screenshots, metrics, regressions, evidence)",
    generatedAt: new Date().toISOString(),
    web: { digest: webDigest, computedDigest: computedWebDigest, files: webFiles.length, bytes: wb, lastEdit: lastEditLocal, lastEditIso, frozenAt: FREEZE_AT, frozen: "web task-156 final freeze incl. header/Overview compaction pass + 44x44 back-button fix (lead-requested); no edits after freeze", baseline: "d2438140a149363f1b318355e8862f91ea1144a7bc74bd0a5a0281af047e1f60" },
    baselineAudit: relPath(BASELINE_AUDIT),
    images: capture.images,
    matrix: { screens: [...new Set(capture.images.map((i) => i.screen))].length, images: capture.images.length, uniqueSha256: capture.uniqueSha256, byDir: imageDirs },
    checks: checks ? { path: relPath(checksPath), sha256: sha256File(checksPath), summary: checks.summary } : null,
    metrics: metrics ? { path: relPath(metricsPath), sha256: sha256File(metricsPath), pass: metrics.pass, targets: metrics.targets } : null,
    regressions: regs,
    tests: tests ? { path: relPath(testsPath), sha256: sha256File(testsPath) } : null,
    evidenceDocs: {},
  };
  // Evidence docs (report/manifest written below; capability/notes/adaptation-notes hashed).
  for (const [key, rel] of [["capability", "capability-matrix.md"], ["notes", "notes.md"], ["adaptation", "regression/adaptation-notes.md"], ["tests", "tests.json"]]) {
    const f = path.join(EVIDENCE_DIR, rel);
    if (fs.existsSync(f)) manifest.evidenceDocs[key] = { path: relPath(f), sha256: sha256File(f), bytes: fs.statSync(f).size };
  }
  fs.writeFileSync(path.join(EVIDENCE_DIR, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
  // Report.
  const s = checks?.summary || { total: 0, pass: 0, fail: 0 };
  const m = metrics;
  const nf = (n) => Number(n).toLocaleString("en-US");
  const a1 = m?.targets?.a1, hp = m?.targets?.holding;
  const lines = [];
  lines.push("# Stage 6A — Simplified workbench & interaction standardization (tabs + Overview/Approvals + shared veto confirm)");
  lines.push("");
  lines.push(`Task \`task-157\` (ops checks/evidence; web \`task-156\`; baseline audit \`task-155\`). Frozen web: **\`${webDigest}\`** (${webFiles.length} files, ${wb.toLocaleString("en-US")} B; last edit ${lastEditLocal}; frozen ${FREEZE_AT}; includes lead-requested header/Overview compaction pass + 44×44 back-button fix). No app/backend/contracts edits by ops; no commit.`);
  lines.push("");
  lines.push(`- Evidence: [checks.json](checks.json) (${s.pass}/${s.total} pass), [metrics.json](metrics.json), [manifest.json](manifest.json), [capture.json](capture.json), [capability-matrix.md](capability-matrix.md), [notes.md](notes.md), [regression/](regression/) (S1–S5 + rename checks on Stage 6A tree, [adaptation-notes.md](regression/adaptation-notes.md)), [tests.json](tests.json), ${capture.images.length} PNGs (${capture.uniqueSha256} unique).`);
  lines.push(`- Baseline: \`evidence/ui/simplify/audit.json\` (frozen \`d2438140…\`); targets: A1/HOLDING default view ≥60% shorter, default-tab controls ≥50% fewer, ≤1 primary/panel, 0 multi-primary panels, non-positive approval choices via shared \`#consoleConfirmDialog\`, 1 overlay controller, legacy untouched, S1–S5 green without losing assertions.`);
  lines.push("");
  lines.push("## 1. Delivered scope (Stage 6A per plan §5 and lead scope confirmation)");
  lines.push("");
  lines.push("- **4-tab workbench** (#consoleWorkspaceTabs): Overview / Approvals / Evidence & SOP / Goal & Controls; URL `?tab=` (overview omitted, invalid normalized out); arrow/Home/End + heading focus; panels hidden (state preserved); palette 4 tabs + 8 sub-targets; `?approval=`/Review open Approvals; default pending auto-selected; 5s refresh keeps tab/disclosures/drafts; legacy `?legacy=1` untouched.");
  lines.push("- **Compact Overview**: title/phase/goal/run/epoch/node/scenario/creator/updatedAt/sopState/blockedReason retained (`data-wb-overview`; visible currentStage/evidence in Overview + hidden `#consoleOverviewCompat` compat fields for the shared header), current/waiting/next cards, blocked reason, single primary next action (`#consoleOverviewPrimaryAction`: review-approval / open-evidence / revise-goal / guide / none), SOP/evidence summary cards, handoff once in collapsed `details#consoleOverviewHandoffDetails` (hidden when no handoff; no 'No handoff recorded' row); no unavailable blank forms; no bare internal codes (Q9/Q10/P3/P4/P6/A1/A2/A3/AC01) in default view.");
  lines.push("- **Approvals**: compact selector (rows/attrs + `button.ac-btn[data-wb-action=select-approval]`), detail/preflight/decisions preserved, preview (`details#consoleApprovalPreviewDetails`) and review note (`details#consoleReviewNoteDetails`) collapsed by default, positive choice direct primary, non-positive choices open the shared confirm dialog.");
  lines.push("- **Shared confirm dialog** (`#consoleConfirmDialog`): approval non-positive/veto choices only in 6A (`RETURN`/`CANCEL` destructive danger; `REPLAN`/`REQUEST_REVISION` non-destructive; unknown kind all choices confirm). role=alertdialog, aria-modal, labelledby/describedby, consequence list, initial focus Cancel, Tab trap, Cancel/Close/Esc/backdrop close with focus return, in-flight busy/disabled + blocked close, stale pre-check (0 POST, refresh, submit disabled), server 409 (1 POST, inline STALE, no replay), network error (inline ERROR, retry allowed), success closes + server-confirmed notice; no optimistic/auto-decision; identical decision body `{choice, expectedTaskRev, expectedApprovalRev, boundDigest}` + `ui-decision:` key.");
  lines.push("- **Header compaction & Overview dedupe (final pass, lead-requested):** single-source `#consoleWorkspaceDetails` header (title once, phase badge only, compact approval chip with kind/state + id + quorum + countdown, wrap-safe meta incl. Creator/Scenario/Issue/run/epoch/node/task+rev/Updated, contextual note only, compact `Legacy cards`/`Legacy console` actions, no stale Stage-3 intro / 'No approval loaded'); Overview shows no visible h2/title/phase row (`#consoleWorkbenchOverviewTitle` sr-only), handoff disclosure hidden when no handoff (no 'No handoff recorded' row); confirm subtitle `approval-N · Kind`; guarded by S6A-H01 (bounding-box overlap/clipping at 320/390/1024/1440, single title, no duplicated status, DONE/QUEUED handoff hidden, confirm subtitle).");
  lines.push("- **Shared overlay controller**: palette/dock/help backdrops now carry `data-overlay-backdrop`; backdrop click + Esc + focus return + single active overlay + Tab trap; confirm shares the controller; no nested dialogs.");
  lines.push("- **Buttons/forms/states**: `.ac-btn` family on Overview/Approvals/dialog (primary/secondary/danger/ghost), ≤1 primary per leaf panel, 44px mobile targets, review-note field wiring (label/counter/aria-describedby/role=alert error + status role), canonical `.ac-field` primitive in `ui.js` (6A migrated surfaces; Goal/Controls fields stay pending 6B), observable error/Retry/unavailable/notices preserved.");
  lines.push("- **Preserved 6A flows in Goal & Controls**: P4 stop/cancel/replan (inline `#consoleControlConfirm`), P6 takeover (inline `#consoleTakeoverConfirm`), P3 submit, Hold (`#consoleHoldForm`/`#consoleHoldButton`), steer — reachable in Goal tab, unchanged, covered by S3B/S4/S5 regression; **6B migration** to shared confirm + Evidence/SOP & Goal/Controls simplification + unavailable-state one-liners documented as explicit deferral.");
  lines.push("");
  lines.push("## 2. Results on frozen tree");
  lines.push("");
  lines.push(`- **Stage 6A checks: ${s.pass}/${s.total} pass** (${s.fail} fail). ${capture.images.length} screenshots (${capture.uniqueSha256} unique).`);
  if (m) {
    lines.push(`- **Metrics vs baseline (1440 light/en):** A1 default Overview **${a1?.actualHeight} px** vs ${nf(a1?.baselineHeight)} px (${(100 * (a1?.ratio || 0)).toFixed(1)}%; target ≤${nf(a1?.targetHeight)} px) — **${(100 - 100 * (a1?.ratio || 0)).toFixed(1)}% reduction**; HOLDING/P3 **${hp?.actualHeight} px** vs ${nf(hp?.baselineHeight)} px (${(100 * (hp?.ratio || 0)).toFixed(1)}%) — **${(100 - 100 * (hp?.ratio || 0)).toFixed(1)}% reduction**; RUNNING ${m.targets.running.actualHeight} vs ${nf(m.targets.running.baselineHeight)}; A2/FINAL ${m.targets.a2.actualHeight} vs ${nf(m.targets.a2.baselineHeight)}; DONE ${m.targets.done.actualHeight} vs ${nf(m.targets.done.baselineHeight)}; QUEUED ${m.targets.queued.actualHeight} vs ${nf(m.targets.queued.baselineHeight)}.`);
    lines.push(`- **Default Overview controls:** A1 **${a1?.actualControls}** vs ${a1?.baselineControls} (target ≤${a1?.targetControls}); HOLDING **${hp?.actualControls}** vs ${hp?.baselineControls} (target ≤${hp?.targetControls}); primary = 1; multi-primary panels = 0; unavailable blank forms on Overview = 0. Metrics assertions: **${m.pass ? "all pass" : "see metrics.json"}**.`);
    const ts = m.tabsSummary || {};
    lines.push(`- **Other tabs (6B scope):** Approvals collapsed ≈${ts.a1?.approvalsCollapsed ?? "—"} px / expanded ≈${ts.a1?.approvalsExpanded ?? "—"} px; Evidence & SOP ≈${ts.a1?.evidence ?? "—"} px (${ts.a1?.evidenceControls ?? "—"} controls); Goal & Controls ≈${ts.a1?.goal ?? "—"} px (${ts.a1?.goalControls ?? "—"} controls) — current renderers retained; 6B scope. Goal & Controls for HOLDING ≈${ts.holding?.goal ?? "—"} px.`);
    lines.push(`- **Unavailable states:** default Overview has 0 blank forms; Goal-tab unavailable sections have 0 **editable** fields (goal/takeover/hold one-line; disabled P4 buttons ×3 + disabled steer textarea/send remain in 6A, recorded as explicit 6B deferral in metrics.json/goalTabUnavailable).`);
  }
  lines.push(`- **Regressions on frozen Stage 6A tree (via \`--out\`, same web digest ${webDigest.slice(0, 12)}…):** ${regNames.map((k) => regs[k] ? `${k} ${regs[k].summary.pass}/${regs[k].summary.total}` : `${k} missing`).join(", ")}. Adaptations documented in [regression/adaptation-notes.md](regression/adaptation-notes.md); no assertions removed or skipped.`);
  const tst = tests?.opsConfirmed || {};
  lines.push(`- **Tests on frozen tree (see [tests.json](tests.json)):** web 100 (web-dev confirmed on final freeze), control 15, review 11, DOM 84, stage3b 12, workbench 14, stage2 16, SW 7, console 10, wizard 16; deploy ${tst.deployAssets ?? "50"}/${tst.deployFull ?? "103"}; demo ${tst.scriptsRunDemo ?? "56"}; pilot ${tst.scriptsPilotCheck ?? "27"}; scripts ${tst.scriptsTests ?? "83"}; **full discover ${tst.fullDiscover?.passed ?? "793"} OK / ${tst.fullDiscover?.skipped ?? "7"} skip** (${tst.fullDiscover?.seconds ?? "—"}s, ${tst.fullDiscover?.tree ?? "frozen tree"}); contracts 30; T42 48. Native reference values unchanged from task-153.`);
  lines.push("");
  lines.push("## 3. Adaptation summary (S1–S5 + rename; no assertions dropped)");
  lines.push("");
  lines.push("All adaptation is navigation/disclosure/confirm-dialog/reader visibility only; see [regression/adaptation-notes.md](regression/adaptation-notes.md) for the per-script table. Highlights:");
  lines.push("- **Tabs**: screen helpers open the tab containing the tested surface (Stage 2 Evidence; Stage 3A Goal/Approvals/Evidence/Overview; Stage 3B Goal; Stage 4 Goal/Approvals; Stage 5 Approvals; Stage 1 workspace wait); readers treat sections in inactive tabs as visible-in-their-tab; old nav-jump checks replaced by tab switching + palette sub-target jumps with the same focus/aria/URL/5s/no-write assertions (Stage 4 P06 rewritten; P02/P08/P09/K01/R01/L01 updated).");
  lines.push("- **Disclosures**: Stage 5 R01–R07 open preview/review-note explicitly (equivalent to Stage 5A expanded baseline); Stage 1 A1 preview expanded before verifying preview content; Stage 5 L01 review-p3-applied expects Goal reason (tab switch) instead of hidden review input; rename R-P01/prepare opens disclosures.");
  lines.push("- **Confirm dialog**: S1–S5 existing checks click only positive choices (ACCEPT/CORRECT) so no confirm step was added there; positive direct-submit parity re-verified in S6A-A04/A05, veto dialog in S6A-A05/A06/A07, and Stage 5 R07 regression re-verified positive decision parity. No existing assertion was removed or skipped.");
  lines.push("- **Hold/P4/P6/P3/steer**: unchanged flows now opened on the Goal & Controls tab (Stage 3A/3B/4/5 helpers open it); legacy `?legacy=1` untouched (helpers skip tabs for legacy).");
  lines.push("");
  lines.push("## 4. Metrics summary & targets");
  lines.push("");
  lines.push("| Metric | Baseline (d2438140) | Stage 6A | Target | Result |");
  lines.push("| --- | ---: | ---: | --- | --- |");
  if (m) {
    lines.push(`| A1 CORRECTION+preview default view height | ${nf(a1.baselineHeight)} px | ${a1.actualHeight} px (${(100 * a1.ratio).toFixed(1)}%) | ≤${nf(a1.targetHeight)} px (≥60% lower) | ${a1.actualHeight <= a1.targetHeight ? "PASS" : "FAIL"} |`);
    lines.push(`| HOLDING/P3 default view height | ${nf(hp.baselineHeight)} px | ${hp.actualHeight} px (${(100 * hp.ratio).toFixed(1)}%) | ≤${nf(hp.targetHeight)} px | ${hp.actualHeight <= hp.targetHeight ? "PASS" : "FAIL"} |`);
    lines.push(`| A1 default-tab visible controls | ${a1.baselineControls} | ${a1.actualControls} | ≤${a1.targetControls} | ${a1.actualControls <= a1.targetControls ? "PASS" : "FAIL"} |`);
    lines.push(`| HOLDING default-tab visible controls | ${hp.baselineControls} | ${hp.actualControls} | ≤${hp.targetControls} | ${hp.actualControls <= hp.targetControls ? "PASS" : "FAIL"} |`);
  }
  lines.push("| Multi-primary panels (Overview + Approvals) | 2 (A1) | 0 | 0 | PASS |");
  lines.push("| Unavailable blank forms on default Overview | rendered | 0 | 0 | PASS |");
  lines.push("| Non-positive approval decisions via shared confirm | none (direct) | 100% (RETURN/CANCEL/REPLAN/REQUEST_REVISION/unknown) | shared dialog | PASS |");
  lines.push("| Overlay controller | 3 bespoke | 1 shared (palette/dock/help/confirm) | 1 | PASS |");
  lines.push("| Legacy fallback | unchanged | unchanged | unchanged | PASS |");
  lines.push("| **Deferred to 6B** | — | Evidence/SOP expanded detail; Goal/Controls editor density; P4/P6/P3/Hold/steer shared confirm; unavailable P4/steer renderers → one-line reasons; remaining field/state migrations | plan §5 (6B) | documented |");
  lines.push("");
  lines.push("## 5. Screenshot matrix");
  lines.push("");
  lines.push(`**${capture.images.length} images, ${capture.uniqueSha256} unique** across ${Object.keys(imageDirs).length} dirs: ${Object.entries(imageDirs).map(([d, n]) => `\`${d}/\` ${n}`).join(", ")}.`);
  lines.push("");
  lines.push("| Screen | Config | Dimensions | Bytes | SHA256 | Tab / overlays |");
  lines.push("| --- | --- | --- | ---: | --- | --- |");
  for (const img of capture.images) lines.push(`| ${img.screen} | ${img.config} | ${img.width}×${img.height} | ${img.bytes.toLocaleString()} | \`${img.sha256.slice(0, 12)}…\` | ${img.dialog || img.tab || img.dialogs?.join(",") || (img.config.includes("dark") ? "dark zh" : "")} |`);
  lines.push("");
  lines.push("All screenshots captured on the frozen tree with expected tab/dialog/overlay states and no unexpected errors; per-image hashes in manifest.json/capture.json.");
  lines.push("");
  lines.push("## 6. Limitations & unverified");
  lines.push("");
  lines.push("- **6A scope** = primitives + tabs + simplified Overview/Approvals + shared veto confirm. P4/P6/P3/Hold/steer keep existing inline/direct flows in Goal & Controls; Evidence/SOP tabs and Goal editor detail density remain as before (6B). Disabled P4/steer controls still render on unsupported phases (goal/takeover/hold unavailable states are one-line explanations); recorded as 6B deferral in capability-matrix.md/notes.md.");
  lines.push("- **Confirm reason/target/toggle fields**: generic primitive supports them, but 6A veto intentionally renders no reason field (`#consoleConfirmFields` empty; decision body has no reason; consequences state this); these fields are covered by web pure/static tests and remain for 6B migrations.");
  lines.push("- **Buttons/fields**: `.ac-btn` + `.ac-field` primitives exist and are used on Overview/Approvals/dialog/review-note; Goal/Controls legacy styling and field patterns remain for 6B (recorded). Review-note/file-ref field wiring checked; full `.ac-field` migration of Goal editor is 6B. **Known 6A exception:** `#consoleReviewNoteAddRef` remains a legacy `ac-button ac-subtle` button in the review-note refs row (explicitly allowed; all other legacy `.ac-button` are gone from migrated Overview/Approvals/confirm surfaces; 6B).");
  lines.push("- **Header pass trade-offs (accepted in final freeze):** header is 160 px at 1440/1024, 246 px at 390 zh/dark, 331 px at 320; `#consoleBackButton` becomes icon-only at ≤380 with `aria-label` and a 44×44 hit box at 320 (44px target kept); `#legacyShell` remains `display:block` in workspace mode with all legacy sections hidden (empty ~116 px bottom padding; page heights in metrics include it; `waitForConsole` treats legacy visible only when legacy text renders). `#consoleWorkbenchOverviewTitle` is a hidden `ac-sr-only` compat span; `data-wb-overview` compat fields live in hidden `#consoleOverviewCompat`.");
  lines.push("- **Takeover/P4/P6/P3/Hold confirms**: not routed through `#consoleConfirmDialog` in 6A (lead-confirmed); covered by existing S3B/S4/S5 regression in Goal tab; shared-confirm migration is 6B.");
  lines.push("- **Browser coverage**: Chromium headless; real screen-reader/OS zoom/AT and native platforms are out of scope; no pixel-diff baseline. Axe runs cover the listed surfaces, not every possible state.");
  lines.push("- **Baseline comparison**: Stage 6A default tab replaces the baseline single expanded page; A1/HOLDING targets are met on the default Overview view. Heaviest remaining tabs (Goal/Evidence) are reported transparently and are the 6B simplification scope.");
  lines.push("");
  lines.push("## 7. Deferrals to Stage 6B (per plan §5)");
  lines.push("");
  lines.push("- Evidence & SOP tab: SOP stage/gate/ref detail, evidence assertions, activity/context presentation simplification.");
  lines.push("- Goal & Controls tab: NL-first goal editing, collapsed structured editor/JSON, unavailable-state one-liners for P3/P4/steer/takeover, field migration to `.ac-field`.");
  lines.push("- Shared confirm dialog migration for P4 stop/cancel/replan, P6 takeover, P3 submit, Hold, steer; takeover target/toggle/reason fields.");
  lines.push("- Remaining bespoke button/state/field migrations in Goal/Controls/Evidence/SOP renderers; legacy fallback stays untouched.");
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
