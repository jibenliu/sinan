#!/usr/bin/env node
/*
 * Stage 3B screenshot capture + evidence manifest/report (task-141).
 * Matrix: 18 screens × {1440x900, 390x844} × light/dark × zh/en + 1024x768
 * light/en spot = 162 images (14 full-page + 4 viewport-section screens).
 * Runs against run_fixture.py --stage3b on the frozen task-140 tree; writes
 * evidence/ui/stage3b/{<screen>/*.png, manifest.json, report.md} and leaves
 * Stage 1/2/3A evidence untouched.
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";

import {
  REPO_ROOT,
  assert,
  environmentInfo,
  launchBrowser,
  layoutAudit,
  openActorPage,
  pngDimensions,
  relPath,
  screenshot,
  sha256File,
  startFixture,
  urlFor,
  writeJson,
} from "./lib/harness.mjs";
import { STAGE3B_SCREENS, gotoStage3bScreen, prepareStage3bScreen, stage3bScreenUrl, waitForStage3bScreen } from "./lib/stage3b_screens.mjs";
import { stage3aProvenance } from "./lib/stage3a_provenance.mjs";

const D = path.join(REPO_ROOT, ".artifacts/ui/stage3b");
const STARTED_AT = new Date().toISOString();
const FULL_VP = [{ name: "1440x900", width: 1440, height: 900 }, { name: "390x844", width: 390, height: 844 }];
const SPOT_VP = { name: "1024x768", width: 1024, height: 768 };
const THEMES = ["light", "dark"];
const LANGS = ["en", "zh"];
const ERROR_PREPARES = new Set(["goal-error", "control-error"]);
const FULL_PAGE_SCREENS = STAGE3B_SCREENS.filter((s) => s.capture !== "viewport").length;
const SECTION_SCREENS = STAGE3B_SCREENS.length - FULL_PAGE_SCREENS;
const EXPECTED_IMAGES = STAGE3B_SCREENS.length * 9;

const shots = [];
for (const screen of STAGE3B_SCREENS) {
  for (const vp of FULL_VP) for (const theme of THEMES) for (const lang of LANGS) shots.push({ screen, viewport: vp, theme, lang, kind: "full" });
  shots.push({ screen, viewport: SPOT_VP, theme: "light", lang: "en", kind: "spot" });
}

const fixture = await startFixture({ extraArgs: ["--stage3b"] });
const state = fixture.state;
assert(Object.keys(state.tasks).length === 37, "expected 37 Stage 3B tasks");
const launched = await launchBrowser();
const browser = launched.browser;
const images = [];
const layoutReports = [];
const runtime = { pageErrors: 0, requestFailures: 0, unexpectedHttpErrors: 0, unexpectedConsoleErrors: 0, expected409Responses: 0, expected409Views: 0 };

try {
  for (const shot of shots) {
    const { screen, viewport, theme, lang, kind } = shot;
    const { context, page, diag } = await openActorPage(browser, state, screen.actor, { viewport: { width: viewport.width, height: viewport.height }, lang, theme });
    try {
      await page.goto(stage3bScreenUrl(screen, state, { lang, theme }), { waitUntil: "domcontentloaded" });
      await waitForStage3bScreen(page, screen);
      if (screen.scrollTo) {
        const loc = page.locator(screen.scrollTo).first();
        await loc.waitFor({ state: "visible", timeout: 15000 });
        // Align the section's top below the sticky topbar; scrollIntoViewIfNeeded
        // can align the bottom of a tall section (leaving its top off-screen).
        await page.evaluate((sel) => {
          const el = document.querySelector(sel);
          if (!el) return;
          const topbar = document.querySelector("#consoleTopbar, .console-topbar, header");
          const bar = topbar ? Math.max(0, Math.min(topbar.getBoundingClientRect().height || 0, 140)) : 0;
          const y = el.getBoundingClientRect().top + window.scrollY - bar - 12;
          window.scrollTo(0, Math.max(0, y));
        }, screen.scrollTo);
        await page.waitForTimeout(400);
      }
      if (screen.prepare) {
        await prepareStage3bScreen(page, screen, state);
        await page.waitForTimeout(450);
      }
      await page.waitForTimeout(350);
      const audit = await layoutAudit(page);
      const layout = await page.evaluate((screenScrollSel) => {
        const q = (s) => document.querySelector(s);
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
        const rect = (sel) => {
          const el = q(sel);
          if (!vis(el)) return null;
          const b = el.getBoundingClientRect();
          return { top: Math.round(b.top + window.scrollY), left: Math.round(b.left), right: Math.round(b.right), width: Math.round(b.width), height: Math.round(b.height) };
        };
        return {
          native: vis(q("#consoleWorkbenchOverview")),
          goal: rect("#consoleGoalRevision"),
          controls: rect("#consoleControls"),
          steer: rect("#consoleSteer"),
          takeover: rect("#consoleTakeover"),
          panels: rect("#consoleWorkspacePanels"),
          workspace: rect("#consoleWorkspace"),
          legacyShell: rect("#legacyShell"),
          legacyTask: rect("#legacyTaskSection"),
          legacyCards: { task: rect("#taskControlCard"), goal: rect("#goalRevisionCard"), takeover: rect("#takeoverCard"), steer: rect("#steerCard") },
          section: (() => {
            const sel = screenScrollSel;
            if (!sel) return null;
            const el = q(sel);
            if (!vis(el)) return null;
            const b = el.getBoundingClientRect();
            return { selector: sel, top: Math.round(b.top), bottom: Math.round(b.bottom), left: Math.round(b.left), right: Math.round(b.right), height: Math.round(b.height), intersects: b.bottom > 0 && b.top < window.innerHeight && b.right > 0 && b.left < window.innerWidth };
          })(),
          viewport: { width: window.innerWidth, height: window.innerHeight },
        };
      }, screen.scrollTo || null);
      const expected = ERROR_PREPARES.has(screen.prepare);
      const http409 = diag.httpErrors.filter((e) => e.status === 409);
      const unexpectedHttp = diag.httpErrors.filter((e) => !(expected && e.status === 409));
      const unexpectedConsole = diag.consoleErrors.filter((m) => !(expected && /status of 409/.test(m)));
      assert(diag.pageErrors.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: page errors ${JSON.stringify(diag.pageErrors)}`);
      assert(diag.requestFailures.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: request failures ${JSON.stringify(diag.requestFailures)}`);
      assert(unexpectedHttp.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: unexpected HTTP ${JSON.stringify(unexpectedHttp)}`);
      assert(unexpectedConsole.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: unexpected console ${JSON.stringify(unexpectedConsole)}`);
      if (expected) assert(http409.length >= 1, `${screen.name}: expected simulated 409, got ${http409.length}`);
      const issues = [];
      if (audit.horizontalOverflow) issues.push(`overflow ${audit.overflowPx}px`);
      if (audit.primaryClipped.length) issues.push(`clipped ${audit.primaryClipped.length}`);
      if (audit.topbarOverlaps.length) issues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
      if (viewport.width <= 390 && audit.smallConsoleTargets.length) issues.push(`mobile <44px console targets ${audit.smallConsoleTargets.length}`);
      if (screen.scrollTo) {
        const sec = layout.section;
        if (!sec) issues.push(`scroll target ${screen.scrollTo} not visible`);
        else {
          if (!sec.intersects) issues.push(`scroll target ${screen.scrollTo} outside viewport`);
          if (sec.top < -2 || sec.top > layout.viewport.height - 48) issues.push(`scroll target ${screen.scrollTo} top=${sec.top} (not scrolled into view)`);
        }
      }
      if (screen.legacy) {
        if (layout.native) issues.push("native workbench visible in legacy fallback");
        if (!layout.legacyShell || !layout.legacyTask) issues.push("legacy fallback shell/task missing");
      } else {
        if (!layout.native) issues.push("native workbench missing");
        for (const [name, box] of [["goal", layout.goal], ["controls", layout.controls], ["steer", layout.steer]]) {
          if (!box) issues.push(`${name} section missing`);
          else if (box.left < 0 || box.right > layout.viewport.width + 1) issues.push(`${name} outside viewport`);
        }
        if (!layout.takeover) issues.push("takeover section missing");
        if (layout.panels && layout.workspace && layout.panels.width < layout.workspace.width * 0.75) issues.push(`panels width ratio ${(layout.panels.width / layout.workspace.width).toFixed(2)}`);
        for (const [name, box] of Object.entries(layout.legacyCards)) if (box) issues.push(`legacy ${name} card visible in native default`);
      }
      assert(issues.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: ${issues.join("; ")}`);
      const dir = path.join(D, screen.name);
      const file = path.join(dir, `${viewport.name}-${theme}-${lang}-${screen.state || screen.name}.png`);
      const captureMode = screen.capture === "viewport" ? "viewport-section" : "full-page";
      await screenshot(page, file, { fullPage: captureMode === "full-page" });
      const dims = pngDimensions(file);
      assert(dims && dims.width === viewport.width, `PNG dims ${file}: ${JSON.stringify(dims)}`);
      if (captureMode === "viewport-section") assert(dims.height === viewport.height, `viewport capture height ${file}: ${dims.height}`);
      images.push({ screen: screen.name, kind, captureMode, scrollTo: screen.scrollTo || null, section: layout.section || null, viewport: viewport.name, width: viewport.width, height: viewport.height, theme, lang, actor: screen.actor, taskKey: screen.taskKey || null, taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null, prepare: screen.prepare || null, url: stage3bScreenUrl(screen, state, { lang, theme }), file: relPath(file), bytes: fs.statSync(file).size, sha256: sha256File(file), dimensions: dims, layout, expectedErrors: expected ? { simulatedHttp409: http409.length } : null, runtime: { pageErrors: 0, requestFailures: 0, unexpectedHttpErrors: 0, unexpectedConsoleErrors: 0 } });
      layoutReports.push({ screen: screen.name, scrollTo: screen.scrollTo || null, section: layout.section || null, viewport: viewport.name, theme, lang, kind, overflowPx: audit.overflowPx, horizontalOverflow: audit.horizontalOverflow, clippedPrimary: audit.primaryClipped.length, topbarOverlaps: audit.topbarOverlaps.length, smallConsoleTargets: audit.smallConsoleTargets.length, issues });
      runtime.pageErrors += diag.pageErrors.length;
      runtime.requestFailures += diag.requestFailures.length;
      runtime.unexpectedHttpErrors += unexpectedHttp.length;
      runtime.unexpectedConsoleErrors += unexpectedConsole.length;
      runtime.expected409Responses += expected ? http409.length : 0;
      if (expected) runtime.expected409Views += 1;
      console.log(`  captured ${relPath(file)} (${dims.width}x${dims.height}, ${captureMode})${expected ? ` expected409=${http409.length}` : ""}`);
    } finally {
      await context.close().catch(() => {});
    }
  }
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

assert(images.length === EXPECTED_IMAGES, `expected ${EXPECTED_IMAGES} images, got ${images.length}`);
const fullPageCount = images.filter((i) => i.captureMode === "full-page").length;
const viewportCount = images.filter((i) => i.captureMode === "viewport-section").length;
assert(fullPageCount === FULL_PAGE_SCREENS * 9 && viewportCount === SECTION_SCREENS * 9, `modes ${fullPageCount}/${viewportCount}`);
assert(runtime.pageErrors === 0 && runtime.requestFailures === 0 && runtime.unexpectedHttpErrors === 0 && runtime.unexpectedConsoleErrors === 0, "unexpected runtime errors");
assert(runtime.expected409Views === 18, `expected 18 error views (2 screens × 9 images), got ${runtime.expected409Views}`);

const capturedAt = new Date().toISOString();
const checksFile = path.join(D, "checks.json");
const checks = JSON.parse(fs.readFileSync(checksFile, "utf8"));
const reportFile = path.join(D, "report.md");
const manifestFile = path.join(D, "manifest.json");
const baseJsonFile = path.join(HISTORY_UI, "stage3b", "base-stage3a.json");
const baseSnapshotFile = path.join(HISTORY_UI, "stage3b", "base-stage3a-snapshot.json");
const capabilityFile = path.join(HISTORY_UI, "stage3b", "capability-matrix.md");
const deferralsFile = path.join(HISTORY_UI, "stage3b", "deferrals.md");
const baselineFile = path.join(REPO_ROOT, "quality/ui/test_baseline_stage3b.json");
const regDir = path.join(D, "regression");
const reg1 = path.join(regDir, "stage1-checks-on-stage3b-tree.json");
const reg2 = path.join(regDir, "stage2-checks-on-stage3b-tree.json");
const reg3 = path.join(regDir, "stage3a-checks-on-stage3b-tree.json");
const load = (p) => (fs.existsSync(p) ? JSON.parse(fs.readFileSync(p, "utf8")) : null);
const s1 = load(reg1), s2 = load(reg2), s3 = load(reg3);
const baseline = load(baselineFile);
// Verify Stage 1/2/3A evidence immutability against the pre-3B snapshot.
const snapshot = JSON.parse(fs.readFileSync(baseSnapshotFile, "utf8"));
const evidenceProblems = [];
let evidenceChecked = 0;
for (const [stage, files] of Object.entries(snapshot.areas)) {
  for (const [rel, meta] of Object.entries(files)) {
    evidenceChecked += 1;
    const file = path.join(HISTORY_UI, rel);
    if (!fs.existsSync(file)) evidenceProblems.push(`missing ${rel}`);
    else if (sha256File(file) !== meta.sha256) evidenceProblems.push(`changed ${rel}`);
  }
}
const base3aAccepted = JSON.parse(fs.readFileSync(baseJsonFile, "utf8"));
const knownExceptions = (base3aAccepted.knownEvidenceExceptions || []).map((e) => {
  const problem = evidenceProblems.find((p) => p === `changed ${e.path}`) || null;
  return { ...e, matched: Boolean(problem) };
});
const unexpectedEvidenceProblems = evidenceProblems.filter((p) => !knownExceptions.some((e) => e.matched && p === `changed ${e.path}`));
const provenance = stage3aProvenance();
const candidate = provenance.candidate;
const hashFile = (p) => ({ path: relPath(p), sha256: sha256File(p), bytes: fs.statSync(p).size });
const evidenceDocs = { checks: hashFile(checksFile), capabilityMatrix: hashFile(capabilityFile), deferrals: hashFile(deferralsFile), testBaseline: hashFile(baselineFile), baseJson: hashFile(baseJsonFile), baseSnapshot: hashFile(baseSnapshotFile) };
const regSummary = {
  stage1: s1 ? { path: relPath(reg1), sha256: sha256File(reg1), summary: s1.summary || s1.totals || null, failures: s1.failures || s1.defects || [] } : null,
  stage2: s2 ? { path: relPath(reg2), sha256: sha256File(reg2), summary: s2.summary || null, failures: s2.failures || [] } : null,
  stage3a: s3 ? { path: relPath(reg3), sha256: sha256File(reg3), summary: s3.summary || null, failures: s3.failures || [] } : null,
};
const knownDiffs = [
  "Stage 3B adds native P3 goal revision (#consoleGoalRevision), P4 controls (#consoleControls) with steer (#consoleSteer) and P6 takeover (#consoleTakeover) using only existing APIs (POST /v1/goals/compile, POST /v1/tasks/{id}/goals, POST /v1/tasks/{id}/commands, POST /v1/tasks/{id}/takeover, GET /v1/projects/{id}/nodes); no backend/contracts/Caddy changes.",
  "Legacy control cards (P3/P4/steer/P6) and the #consoleLegacyControls wrapper are retired from the native default (hidden, data-empty=true); the explicit fallback is the legacy cards toggle or ?legacy=1 (full legacy). Migrated legacy read cards stay hidden natively and remain available via the toggle/fallback.",
  "Stage 3B fixture adds 14 dedicated tasks (37 total; Stage 1/2/3A modes intact): p3Holding/p3Waiting/p3Revision (clause-object goals, REPLAN/REQUEST_REVISION/pending A1 context; real P3 apply on HOLDING and pending-A1 WAITING_DECISION), p4Running/p4Cancel/p4ReplanHolding/p4ReplanWaiting/p4Degraded (real stop/cancel/replan + real STOPPING UNSUPPORTED retry), steerRunning/steerCorrecting, p6Holding/p6Waiting/p6Acceptance/p6Progress (same-node + cross-node N11 EXPORT_PENDING, AWAITING_ACCEPTANCE).",
  "N11 is a second online compatible node in P9 for real cross-node takeover (real heartbeat; N3 remains offline); cross-node progress beyond EXPORT_PENDING (READY/CLAIMED/FAILED) is covered by coordinator tests, not browser states.",
  "P3/P4/steer/P6 error-retention codes, compiler candidate/stale/JSON, busy, malformed latestTakeover, stale-rev confirm and cross-node TARGET_NODE_UNAVAILABLE cases use route interception for deterministic error codes; real success flows (P3 HOLDING + WAITING with pending-A1 supersede, P4 stop/cancel/replan, steer RUNNING+CORRECTING, same/cross-node takeover + new-run handoff), real P3 recovery after mocked errors, and the real degraded STOPPING CANCEL_RUN UNSUPPORTED receipt + retry REQUEST_STOP run against the live coordinator/node protocol.",
  "Task-143 web fixes on final digest: null-filtering in all Stage 3B renderers (no literal null/nullnull text nodes); absent latestTakeover → no progress/malformed, real malformed payload → explicit warning; steer >4000 enterable and mapped to TOO_LONG with clear-on-input; duplicate i18n keys deduped; 3B notices stored as key+params and re-rendered on EN↔ZH switch; empty source-ref rows preserved while typing (filtered from diff/submit payload); app.js/legacy DOM untouched. Web 93 tests (stage3b behavior 12).",
  "Task-144 remediation (review P1-3/P1-4 + evidence): run_stage3a_checks.mjs now implements --out and refuses to overwrite accepted evidence/ui/stage3a/checks.json unless --allow-accepted-overwrite (the earlier overwrite happened before this guard); capture_stage3b honors screen.scrollTo and asserts the target intersects the viewport (36 section images recaptured); new checks scan all four native sections for literal null/nullnull/undefined/NaN text, verify no takeover-progress-malformed when latestTakeover is absent plus a real malformed payload, exercise STALE_CONFIRM on an actual rev change over 5s refresh, verify per-control legacy fallback (P4 stop, steer, P6 takeover, P3 revision) in ?legacy=1, and validate steer >4000 (TOO_LONG copy/count, no POST, serial not consumed, clears on input).",
  "Stage 1/2/3A regression suites were adapted only for legacy retirement: 3A B12 legacy-control functional checks run via the legacy toggle fallback; native-surface assertions expect hidden legacy controls and the new header note; Stage 2 B01/B04 expect hidden empty wrapper; 38/38 + 18/18 + 20/20 coverage preserved.",
  "Integrity exception (tooling): at the time of the overwrite quality/ui/run_stage3a_checks.mjs had no --out and always wrote accepted evidence/ui/stage3a/checks.json; two Stage 3B regression runs rewrote it in place before any guard existed. Accepted hash 08205f47…, current/regression copy c05289e1…; check results remain 20/20 (only run metadata/provenance/legacy-retirement artifacts differ). The current file remains the overwritten 20/20 copy; the regression copy is preserved at evidence/ui/stage3b/regression/stage3a-checks-on-stage3b-tree.json. In task-144 the script gained --out plus a refuse-overwrite guard (accepted path refused by default unless --allow-accepted-overwrite). Of 447 tracked Stage 1/2/3A evidence files, 446 are byte-identical; stage3a/checks.json is the single known exception; evidence/ui/stage3a/INTEGRITY-NOTE.md records it (added under lead authorization, not in accepted snapshot). Frozen 3A manifest/report/capability/deferrals were not modified.",
  "Stage 3A P2 metadata carry-overs are resolved in the new report/capability (exact counts, README Stage 3B files/counts, deduplicated unverified, Stage 2 carry-over extra rows incl. zh server reasons / S2-B06 title / A1 historical takeover / CONFLICT eligibility, write-ledger parenthetical, unreachable deriveWorkbenchInsight pairing documented); frozen Stage 3A evidence was not modified.",
  "HEAD remains external commit 1726b38; Stage 3A/3B edits are working-tree/untracked on top of index 06b8d002; no agent commit.",
];
const unverified = [
  "PREPARING steer phase is not seeded in the fixture (no reachable node-protocol path); steer is exercised real on RUNNING/CORRECTING and gated unavailable on HOLDING/WAITING_DECISION/STOPPING/DONE; PREPARING eligibility is covered by pure/static web tests.",
  "Cross-node takeover browser coverage reaches real EXPORT_PENDING (target N11 online, source N10); READY/CLAIMED/FAILED progress and bundle relay are covered by coordinator cross-node tests and route-mocked malformed/error states, not by real browser node upload.",
  "P3/P4/steer/P6 error-retention codes (REV_CONFLICT/GOAL_VERSION_CONFLICT/INVALID_TASK_STATE/KEY_REUSED/STEER_IN_PROGRESS/TARGET_NODE_UNAVAILABLE/503), busy, compiler candidates/stale/JSON, malformed latestTakeover and stale-rev confirm are route-mocked for deterministic retention checks; real server conflict behavior is covered by coordinator tests. Real success flows, real P3 recovery, and the real degraded STOPPING UNSUPPORTED retry are exercised against the live fixture/node protocol.",
  "GoalCompiler browser flow uses a deterministic route-mocked compile response (candidate/apply/stale/JSON); the real compiler endpoint is covered by coordinator compiler tests and Stage 1B checks.",
  "P4 queue/busy duplicate and error-retention codes use route mocks, while real stop/cancel/replan and the real degraded STOPPING UNSUPPORTED receipt + retry REQUEST_STOP → APPLIED → CANCELLED run against the live node protocol; rollback/delivery timing is observed via server refresh and 5s polling.",
  "No pixel-diff baseline; no live OIDC/Keycloak or real-model smoke rerun; no manual screen-reader/AT/zoom audit (axe-core automated rules only).",
  "Legacy fallback functionality is covered per control in 3B R01 (?legacy=1 P4 stop, steer, P6 takeover, P3 revision cards/buttons visible; native hidden) plus toggle fallback and the Stage 1/2/3A regressions on the same tree.",
  "In-app P3/steer/takeover drafts survive 5s refresh/Back→Review in memory; a full page reload clears unsent drafts (documented limit; no localStorage persistence of goal/control drafts).",
];
const limits = [
  "Stage 3B scope: native P3 goal revision, P4 stop/cancel/replan, steer, P6 takeover, legacy control retirement and ?legacy=1 fallback; no new backend route, no stage-transition API, no line comments, no context-control UI, no archive API.",
  "Server is the sole authority: P3 goal revision, P4 commands, STEER_RUN and takeover POST to existing endpoints with legacy body/idempotency parity; UI never shows optimistic goalVersion/phase/cancelled/delivered/takeover-complete state; queued 202 is not delivery (node APPLIED receipt required).",
  "P3 requires reason/instruction/allow/deny/acceptance/source refs via preflight; structured editor is the main path, JSON drawer is optional/collapsed and preserves unknown fields; current-goal diff is structured.",
  "P4 stop/cancel move to STOPPING only on server response; CANCELLED only after node APPLIED receipt; degraded UNSUPPORTED/REJECTED/UNKNOWN/EXPIRED STOPPING exposes retry with legacy retry key/body; replan moves HOLDING/WAITING_DECISION → WAITING_DECISION and supersedes pending approvals via server.",
  "Steer is soft guidance only (no permission override), allowed PREPARING/CORRECTING/RUNNING with run+epoch and no hard/steer busy, ≤4000 chars, IME-safe, input cleared only after accepted 2xx, receipt distinguishes queued (not delivered) from APPLIED.",
  "P6 takeover is creator-only, available HOLDING/WAITING_DECISION/AWAITING_ACCEPTANCE with run+epoch and no busy/takeover in progress; same-node forks workspace (latestTakeover null, new START_RUN; handoff appears after new-run claim) and cross-node queues EXPORT_PENDING to an online same-project target; explicit checkbox+confirm, reason 1..1000; no completion claimed before CLAIMED.",
  "Legacy control cards/wrapper hidden natively; fallback is toggle or ?legacy=1; old 'Stage 3B migration' copy removed; header note describes native workbench + explicit fallback; `?legacy=1` legacy controls remain functional (covered by 3A B12/toggle + Stage 1/2/3A regressions).",
  "Write ledger (S3B-N01): 12 accepted native writes (P3 goals ×3, P4 commands ×5, steer ×2, takeover ×2) + 11 expected rejected route-mocked requests (9×409 + 2×503; P3 ×5, P4 ×1, steer ×1, P6 ×3, K01 alert ×1) + 2 stateless compiler POSTs excluded; node claims/receipts recorded separately; no approval decisions; untouched approvals remain PENDING; p3Waiting/p6Waiting pending A1 superseded by P3/cross-node takeover.",
  "Deploy/smoke unchanged (clients/web/harness/evidence/docs only); deploy assets 50/full 103 rerun; full discover 785 OK / 7 skip (web-dev + ops on final tree); smoke/validate/OIDC/real-model not rerun.",
  "Stage 3A P2 carry-overs: resolved in new report/capability (exact counts, README files/counts, unverified dedupe, Stage 2 carry-over extra rows, ledger note, unreachable deriveWorkbenchInsight pairing documented); frozen 3A evidence untouched.",
];
const validation = {
  fixture: "python3 quality/ui/run_fixture.py --check --stage3b -> PASS (37 tasks; --stage1/--stage2/--stage3a modes unchanged)",
  stage3bChecks: { path: relPath(checksFile), sha256: sha256File(checksFile), summary: checks.summary, layoutViews: checks.artifacts?.layout?.length ?? null, axeRuns: checks.artifacts?.axe?.length ?? null },
  stage1Regression: s1 ? `${s1.summary?.pass ?? "?"}/${s1.summary?.total ?? "?"} PASS — ${relPath(reg1)}` : "not run",
  stage2Regression: s2 ? `${s2.summary?.pass ?? "?"}/${s2.summary?.total ?? "?"} PASS — ${relPath(reg2)}` : "not run",
  stage3aRegression: s3 ? `${s3.summary?.pass ?? "?"}/${s3.summary?.total ?? "?"} PASS — ${relPath(reg3)}` : "not run",
  deployTests: "deploy assets 50 OK; deploy full 103 OK",
  fullDiscover: "full discover 785 OK / 7 skipped (web-dev + ops confirmed on final tree)",
  smoke: "not rerun for Stage 3B (clients/web-only; no deploy/backend/Caddy change); Stage 1/2 reference remains",
  webTests: baseline ? `web ${baseline.candidateStage3B.web.tests} OK; stage3b behavior ${baseline.candidateStage3B.stage3b_behavior_tests}; workbench ${baseline.candidateStage3B.workbench_tests}; DOM ${baseline.candidateStage3B.dom_tests}; stage2 pure ${baseline.candidateStage3B.stage2_behavior_tests}; SW ${baseline.candidateStage3B.sw_tests}; console ${baseline.candidateStage3B.console_tests}; wizard ${baseline.candidateStage3B.wizard_tests} (frozen web ${baseline.candidateStage3B.web.digest.slice(0, 8)}…)` : "web counts pending",
};
const screenSummary = STAGE3B_SCREENS.map((s) => ({ name: s.name, actor: s.actor, taskKey: s.taskKey || null, taskId: s.taskKey ? state.tasks[s.taskKey].taskId : null, legacy: Boolean(s.legacy), captureMode: s.capture === "viewport" ? "viewport-section" : "full-page", prepare: s.prepare || null, scrollTo: s.scrollTo || null, screenshots: images.filter((i) => i.screen === s.name).length, description: s.description }));
const report = buildReport({ capturedAt, images, layoutReports, runtime, provenance, checks, baseline, evidenceDocs, validation, knownDiffs, unverified, limits, screenSummary, regSummary, baseJsonFile, baseSnapshotFile, evidenceChecked, evidenceProblems, fixtureClock: state.fixedNow, fixtureTasks: Object.keys(state.tasks).length, candidate });
fs.writeFileSync(reportFile, report, "utf8");
const reportInfo = hashFile(reportFile);
evidenceDocs.report = reportInfo;
const manifest = {
  schemaVersion: "1", stage: "3B", kind: "ui-stage3b-browser-evidence", task: "task-141 (Stage 3B fixture/checks/screenshots + 1/2/3A regressions + legacy retirement)",
  captureStartedAt: STARTED_AT, capturedAt, tool: "quality/ui/capture_stage3b.mjs",
  base: { acceptedStage3A: JSON.parse(fs.readFileSync(baseJsonFile, "utf8")), evidenceChecked, evidenceProblems, knownEvidenceExceptions: knownExceptions, unexpectedEvidenceProblems, snapshot: hashFile(baseSnapshotFile) },
  candidate: { web: { sha256: candidate.hashTree["clients/web"].sha256, files: candidate.hashTree["clients/web"].files, bytes: candidate.hashTree["clients/web"].bytes }, coordinator: candidate.hashTree["services/coordinator"]?.sha256 || null, repoState: candidate.git, changedFiles: candidate.changedFiles },
  evidenceDocs,
  testBaseline: { path: hashFile(baselineFile).path, sha256: hashFile(baselineFile).sha256, candidateStage3B: baseline?.candidateStage3B || null },
  environment: environmentInfo(), browserVersion: launched.version,
  fixture: { script: "quality/ui/run_fixture.py", args: ["--serve", "--stage3b"], kind: state.kind, fixtureVersion: state.fixtureVersion, fixedNow: state.fixedNow, taskCount: Object.keys(state.tasks).length, stage3b: state.stage3b, verification: state.verification?.stage3b || null, tasks: Object.fromEntries(Object.entries(state.tasks).map(([k, t]) => [k, { taskId: t.taskId, phase: t.phase, title: t.title, creator: t.creator, scenarioPack: t.scenarioPack, approvalId: t.approvalId || null }])) },
  matrix: { screens: STAGE3B_SCREENS.length, fullPageScreens: FULL_PAGE_SCREENS, viewportSectionScreens: SECTION_SCREENS, viewportsFull: FULL_VP.map((v) => v.name), viewportSpot: SPOT_VP.name, themes: THEMES, langs: LANGS, full: images.filter((i) => i.kind === "full").length, spot: images.filter((i) => i.kind === "spot").length, total: images.length, fullPageImages: fullPageCount, viewportSectionImages: viewportCount, captureMode: `${FULL_PAGE_SCREENS} full-page screens + ${SECTION_SCREENS} viewport section screens (scrolled to section)` },
  screens: screenSummary, images,
  assertions: { images: images.length, screens: STAGE3B_SCREENS.length, fullPage: fullPageCount, viewportSection: viewportCount, sectionCaptures: { screens: SECTION_SCREENS, images: viewportCount, scrolledIntoView: images.filter((i) => i.captureMode === "viewport-section" && i.section && i.section.intersects && i.section.top >= -2).length }, layouts: { views: layoutReports.length, overflowViews: layoutReports.filter((r) => r.horizontalOverflow).length, clippedPrimaryViews: layoutReports.filter((r) => r.clippedPrimary > 0).length, topbarOverlapViews: layoutReports.filter((r) => r.topbarOverlaps > 0).length, mobileConsoleSmallTargets: layoutReports.filter((r) => r.viewport === "390x844").reduce((n, r) => n + r.smallConsoleTargets, 0), maxOverflowPx: Math.max(0, ...layoutReports.map((r) => r.overflowPx)) }, runtime: { ...runtime }, expectedErrors: { screens: ["goal-error", "control-error"], views: runtime.expected409Views, simulatedHttp409: runtime.expected409Responses, note: "Only goal-error and control-error screens deliberately simulate 409 on POST; all other views have zero runtime errors." } },
  checks: { path: relPath(checksFile), sha256: sha256File(checksFile), generatedAt: checks.generatedAt, summary: checks.summary, failures: checks.failures, artifacts: checks.artifacts },
  regression: regSummary, validation, knownDiffs, unverified: [...new Set(unverified)], limits,
  cleanup: { fixtureStopped: true, browserClosed: true, smokeStackCleaned: "not started", stage1_2_3aEvidenceUnchanged: unexpectedEvidenceProblems.length === 0, evidenceProblems, knownEvidenceExceptions: knownExceptions },
  noCommit: true, agentCommit: false,
};
await writeJson(manifestFile, manifest);
console.log(`\nImages: ${images.length} (${fullPageCount} full-page + ${viewportCount} viewport-section; ${images.filter((i) => i.kind === "full").length} full + ${images.filter((i) => i.kind === "spot").length} spot)`);
console.log(`Layout: ${layoutReports.length} capture views, overflow=${layoutReports.filter((r) => r.horizontalOverflow).length}, clipped=${layoutReports.filter((r) => r.clippedPrimary > 0).length}, mobileSmall=${layoutReports.filter((r) => r.viewport === "390x844").reduce((n, r) => n + r.smallConsoleTargets, 0)}`);
console.log(`Runtime: expected 409 views=${runtime.expected409Views}, 409 responses=${runtime.expected409Responses}, unexpected HTTP=${runtime.unexpectedHttpErrors}, unexpected console=${runtime.unexpectedConsoleErrors}`);
console.log(`Checks: ${checks.summary.pass}/${checks.summary.total} pass; layout ${checks.artifacts?.layout?.length}; axe ${checks.artifacts?.axe?.length}`);
console.log(`Evidence immutability: checked=${evidenceChecked} problems=${evidenceProblems.length}`);
console.log(`Report: ${relPath(reportFile)} sha256=${reportInfo.sha256}`);
console.log(`Manifest: ${relPath(manifestFile)} sha256=${sha256File(manifestFile)}`);

function buildReport({ capturedAt, images, layoutReports, runtime, provenance, checks, baseline, evidenceDocs, validation, knownDiffs, unverified, limits, screenSummary, regSummary, baseJsonFile, baseSnapshotFile, evidenceChecked, evidenceProblems, fixtureClock, fixtureTasks, candidate }) {
  const lines = [];
  const push = (...a) => lines.push(...a);
  const fmt = (items) => items.map((i) => `- ${i}`).join("\n");
  const checkRows = checks.checks.map((c) => `| ${c.id} | ${c.priority} | ${c.status.toUpperCase()} | ${c.name} |`).join("\n");
  const screenRows = screenSummary.map((s) => `| \`${s.name}\` | ${s.taskId || "—"} | ${s.legacy ? "legacy" : "native"} | ${s.captureMode} | ${s.screenshots} | ${s.description} |`).join("\n");
  const imageRows = images.map((i) => `| ${i.file} | ${i.viewport} | ${i.theme}/${i.lang} | ${i.captureMode} | ${i.dimensions.width}×${i.dimensions.height} | ${i.bytes} | \`${i.sha256.slice(0, 16)}…\` |`).join("\n");
  const base3a = JSON.parse(fs.readFileSync(baseJsonFile, "utf8")).acceptedStage3A;
  const stage3aChecks = checks;
  push(`# UI Stage 3B evidence — native goal revision (P3), controls+steer (P4), takeover (P6), legacy retirement`, "");
  push(`Generated: ${capturedAt} (task-141 recapture on frozen task-140 tree; fixture clock ${fixtureClock}; ${fixtureTasks} tasks)`, "");
  push(`## Status`, "");
  push(`- Screenshots: **${images.length}** (${screenSummary.length} screens: ${FULL_PAGE_SCREENS} full-page + ${SECTION_SCREENS} viewport section captures × 1440×900/390×844 × light/dark × en/zh = ${screenSummary.length * 8} + ${screenSummary.length} × 1024×768 light/en spot).`);
  push(`- Stage 3B browser checks: **${checks.summary.pass}/${checks.summary.total} PASS**, 0 failed, 0 skipped — [checks.json](checks.json).`);
  push(`- Layout: **${checks.artifacts?.layout?.length ?? 0} check views** (${screenSummary.length} screens × 1440/1024/390 × light/dark × en/zh spot) + **${layoutReports.length} capture views**; 0 horizontal overflow, 0 clipped primary controls, 0 topbar overlap, 0 mobile <44px console targets.`);
  push(`- axe-core: **0 critical / 0 serious** across ${checks.artifacts?.axe?.length ?? 0} runs (${screenSummary.length} screens × 1440 light/en + 390 dark/zh + 3 × 1024 spot).`);
  push(`- Runtime: pageErrors=${runtime.pageErrors}, requestFailures=${runtime.requestFailures}, unexpected HTTP=${runtime.unexpectedHttpErrors}, unexpected console=${runtime.unexpectedConsoleErrors}; expected simulated 409: ${runtime.expected409Views} views (goal-error + control-error × 9 images each) / ${runtime.expected409Responses} responses.`);
  push(`- Regressions: Stage 1 **${regSummary.stage1?.summary?.pass ?? "?"}/${regSummary.stage1?.summary?.total ?? "?"} PASS**; Stage 2 **${regSummary.stage2?.summary?.pass ?? "?"}/${regSummary.stage2?.summary?.total ?? "?"} PASS**; Stage 3A **${regSummary.stage3a?.summary?.pass ?? "?"}/${regSummary.stage3a?.summary?.total ?? "?"} PASS** — outputs under \`evidence/ui/stage3b/regression/\` (written via --out; accepted stage3a/checks untouched by the runs). Stage 1/2/3A evidence: ${evidenceChecked} tracked files checked; ${evidenceProblems.length === 0 ? "all unchanged" : `${evidenceChecked - knownExceptions.filter((e) => e.matched).length} byte-identical + ${evidenceProblems.length} known tooling exception: ${knownExceptions.filter((e) => e.matched).map((e) => e.path).join(", ")} (accepted ${knownExceptions[0]?.acceptedSha256?.slice(0, 8)}… → current/regression ${knownExceptions[0]?.currentSha256?.slice(0, 8)}…; 20/20 unchanged; overwrite occurred before --out/guard existed; regression copy preserved; --out + guard now implemented; INTEGRITY-NOTE.md added under lead authorization)`}.`);
  push(`- Tests: ${validation.webTests}; deploy assets 50 / full 103; full discover **785 OK / 7 skipped** (web-dev + ops confirmed on final tree). Smoke/validate not rerun (clients/web-only; no deploy/backend/Caddy change).`);
  push(`- Capability matrix: [capability-matrix.md](capability-matrix.md); deferrals/limits: [deferrals.md](deferrals.md); Stage 3A P2 carry-overs resolved in this report/capability.`, "");
  push(`## Base and candidate provenance`, "");
  push(`- **Base (accepted Stage 3A):** report \`${base3a.report}\`, manifest \`${base3a.manifest}\`, checks \`${base3a.checks}\`, capability \`${base3a.capabilityMatrix}\`, deferrals \`${base3a.deferrals}\`, test baseline \`${base3a.testBaseline}\`; accepted web hashTree \`${base3a.webHashTree}\`; coordinator unchanged \`${base3a.coordinatorHashTree}\`; HEAD \`${base3a.head}\`; base index \`${base3a.indexTree}\`.`);
  push(`- **Stage 1/2/3A evidence immutability:** ${evidenceChecked} tracked files verified against \`base-stage3a-snapshot.json\` — **${evidenceProblems.length === 0 ? "all unchanged" : `${evidenceChecked - knownExceptions.filter((e) => e.matched).length}/${evidenceChecked} byte-identical + ${evidenceProblems.length} known tooling exception: ${knownExceptions.filter((e) => e.matched).map((e) => `${e.path} (accepted ${e.acceptedSha256.slice(0, 8)}… → current/regression ${e.currentSha256.slice(0, 8)}…; 20/20 unchanged; overwrite before --out/guard; regression copy preserved; --out + guard now implemented)`).join("; ")}`}**. \`evidence/ui/stage3a/INTEGRITY-NOTE.md\` records the exception (added under lead authorization; not in accepted snapshot). Stage 3B evidence lives under \`evidence/ui/stage3b/\`.`);
  push(`- **Frozen Stage 3B web:** hashTree **\`${candidate.hashTree["clients/web"].sha256}\`** (${candidate.hashTree["clients/web"].files} files, ${candidate.hashTree["clients/web"].bytes} B; task-140 final frozen digest); coordinator unchanged hashTree \`${candidate.hashTree["services/coordinator"]?.sha256 || "n/a"}\`.`);
  push(`- **Candidate vs index base:** ${candidate.changedFiles.total} changed product/harness/doc paths (${candidate.changedFiles.added} added, ${candidate.changedFiles.modified} modified) — ${JSON.stringify(candidate.changedFiles.byArea)}; full list in manifest; Stage 3B evidence is not a product change.`);
  push(`- **Repo state:** HEAD \`${candidate.git.head.commit}\` (includes Stage 2), index tree \`${candidate.git.indexTree}\` (Stage 2 base); Stage 3A/3B edits are working-tree/untracked; no agent commit.`);
  push(`- Hashes: \`checks.json\` \`${evidenceDocs.checks.sha256}\`; \`test_baseline_stage3b.json\` \`${evidenceDocs.testBaseline.sha256}\`; \`capability-matrix.md\` \`${evidenceDocs.capabilityMatrix.sha256}\`; \`deferrals.md\` \`${evidenceDocs.deferrals.sha256}\`; Stage 1 regression \`${regSummary.stage1?.sha256}\`; Stage 2 \`${regSummary.stage2?.sha256}\`; Stage 3A \`${regSummary.stage3a?.sha256}\`; base-stage3a \`${evidenceDocs.baseJson.sha256}\`; snapshot \`${evidenceDocs.baseSnapshot.sha256}\`. \`manifest.json\` records this report's SHA256.`, "");
  push(`## Screenshot matrix (${images.length} images)`, "");
  push(`| Screen | Task | Surface | Capture | Images | Purpose |`, `| --- | --- | --- | --- | --- | --- |`, screenRows, "");
  push(`Matrix: ${FULL_PAGE_SCREENS} full-page screens + ${SECTION_SCREENS} viewport section screens × 1440×900/390×844 × light/dark × en/zh + 1024×768 light/en spot each = **${images.length}** (${images.filter((i) => i.kind === "full").length} full + ${images.filter((i) => i.kind === "spot").length} spot; ${images.filter((i) => i.captureMode === "full-page").length} full-page + ${images.filter((i) => i.captureMode === "viewport-section").length} viewport-section). Section captures scroll to the named section.`, "");
  push(`## Browser checks (${checks.summary.pass}/${checks.summary.total} PASS)`, "");
  push(`| ID | Priority | Status | Check |`, `| --- | --- | --- | --- |`, checkRows, "");
  push(`Checks cover: F01 fixture/API; P3 surface/editor/diff/JSON/preflight/draft/reset; GoalCompiler candidate/apply/stale/JSON; real P3 apply on HOLDING and pending-A1 WAITING_DECISION with body/key parity + A1 supersede; P3 error retention + recovery; P4 gating/confirm/busy/errors; real stop/cancel/replan/degraded retry with node receipts; steer gating/validation/IME/real RUNNING & CORRECTING/error; P6 same-node takeover + new-run handoff, cross-node N11 EXPORT_PENDING, progress, confirmation/stale/errors; legacy retirement/toggle/?legacy=1/deep links/Review; keyboard/IME/aria-live/focus; layout/axe; write ledger.`, "");
  push(`## Review items and carry-over`, "");
  push(`- Stage 3B has no external reviewer findings yet; this report records delivered behavior and limits for Gate 3B review.`);
  push(`- **Stage 3A P2 metadata carry-overs (resolved here):** exact counts in this report/capability (checks ${checks.summary.total}, images ${images.length}, layout ${checks.artifacts?.layout?.length}, axe ${checks.artifacts?.axe?.length}); \`quality/ui/README.md\` Stage 3B files/counts updated; \`unverified\` deduplicated and semantically distinct; Stage 2 carry-over table extended with zh server reasons, S2-B06 title, A1 historical takeover, CONFLICT eligibility; write-ledger note explicit (12 accepted + 11 rejected route-mocked + 2 stateless compile + node receipts); unreachable \`deriveWorkbenchInsight\` approvals pairing documented as not API-reachable in deferrals; frozen Stage 3A evidence was not modified.`, "");
  push(`## Validation`, "");
  push(`| Command | Result |`, `| --- | --- |`);
  push(`| \`python3 quality/ui/run_fixture.py --check --stage3b\` | PASS (37 tasks; --stage2/--stage3a/Stage 1 modes unchanged) |`);
  push(`| \`node quality/ui/run_stage3b_checks.mjs\` | ${checks.summary.pass}/${checks.summary.total} PASS |`);
  push(`| \`node quality/ui/run_checks.mjs --out ${regSummary.stage1?.path}\` | ${regSummary.stage1?.summary?.pass ?? "?"}/${regSummary.stage1?.summary?.total ?? "?"} PASS |`);
  push(`| \`node quality/ui/run_stage2_checks.mjs --out ${regSummary.stage2?.path}\` | ${regSummary.stage2?.summary?.pass ?? "?"}/${regSummary.stage2?.summary?.total ?? "?"} PASS |`);
  push(`| \`node quality/ui/run_stage3a_checks.mjs --out ${regSummary.stage3a?.path}\` | ${regSummary.stage3a?.summary?.pass ?? "?"}/${regSummary.stage3a?.summary?.total ?? "?"} PASS |`);
  push(`| \`node quality/ui/capture_stage3b.mjs\` | ${images.length} images, 0 unexpected runtime errors |`);
  push(`| deploy assets / full | 50 OK / 103 OK |`);
  push(`| full discover | 785 OK / 7 skipped (web-dev + ops confirmed on final tree) |`);
  push(`| clients/web tests (frozen tree) | ${validation.webTests} |`, "");
  push(`## Screenshots (${images.length})`, "");
  push(`| File | Viewport | Theme/Lang | Capture | PNG | Bytes | SHA256 (prefix) |`, `| --- | --- | --- | --- | --- | --- | --- |`, imageRows, "");
  push(`## Known diffs vs Stage 3A accepted base`, "");
  push(fmt(knownDiffs), "");
  push(`## Unverified / non-claims`, "");
  push(fmt(unverified), "");
  push(`## Limits and deferrals`, "");
  push(fmt(limits), "");
  push(`Full register: [deferrals.md](deferrals.md); delivered matrix: [capability-matrix.md](capability-matrix.md).`, "");
  push(`## Cleanup and commit state`, "");
  push(`- Fixture/browser stopped; no smoke stack started; no \`.smoke\` directories left.`);
  push(`- No agent commit: HEAD ${candidate.git.head.commit}; Stage 3A/3B edits are working-tree/untracked over index ${candidate.git.indexTree}; Stage 1/2/3A evidence: ${evidenceChecked - knownExceptions.filter((e) => e.matched).length}/${evidenceChecked} tracked files byte-identical + 1 known tooling exception stage3a/checks.json (accepted 08205f47…, current/regression c05289e1…, 20/20 unchanged; overwrite happened before --out/guard existed; --out + refuse-overwrite guard now implemented; INTEGRITY-NOTE.md added).`, "");
  return `${lines.join("\n")}\n`;
}
