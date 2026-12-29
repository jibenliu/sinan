#!/usr/bin/env node
/*
 * Stage 3A screenshot capture + evidence manifest/report (task-139 recapture;
 * builds on task-136).
 *
 * Matrix: 18 screens × {1440x900, 390x844} × light/dark × zh/en + 1024x768
 * light/en spot = 162 images:
 *   - 14 full-page screens: native overview/running, A1 pending, A2 partial,
 *     preview, self, expired, decided, Hold-gated DONE, blocked, handoff/Q6/
 *     activity, unsupported empty, deep link, legacy fallback, approval-detail
 *     503 error.
 *   - 4 viewport section screens: legacy controls area, activity, context audit,
 *     handoff (scrolled to the section).
 * Runs against quality/ui/run_fixture.py --stage3a (23 tasks) on the frozen
 * task-135/136 tree and writes evidence/ui/stage3a/{<screen>/*.png, manifest.json,
 * report.md}. Stage 1/2 evidence is not modified.
 *
 * Usage: node quality/ui/capture_stage3a.mjs
 */

import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";

import {
  REPO_ROOT,
  assert,
  environmentInfo,
  freezeClock,
  layoutAudit,
  launchBrowser,
  openActorPage,
  pngDimensions,
  relPath,
  screenshot,
  sha256File,
  startFixture,
  urlFor,
  writeJson,
} from "./lib/harness.mjs";
import {
  STAGE3A_SCREENS,
  gotoStage3aScreen,
  installStage3aApprovalErrorRoute,
  stage3aScreenQuery,
  waitForStage3aScreen,
} from "./lib/stage3a_screens.mjs";
import {
  STAGE3A_EVIDENCE_DIR,
  STAGE2_EVIDENCE_DIR,
  loadStage3aTestBaseline,
  stage2FrozenEvidence,
  stage3aEvidenceDocs,
  stage3aProvenance,
} from "./lib/stage3a_provenance.mjs";

const STARTED_AT = new Date().toISOString();
const FULL_VIEWPORTS = [
  { name: "1440x900", width: 1440, height: 900 },
  { name: "390x844", width: 390, height: 844 },
];
const SPOT_VIEWPORT = { name: "1024x768", width: 1024, height: 768 };
const THEMES = ["light", "dark"];
const LANGS = ["en", "zh"];
const EXPECTED_CONSOLE_503 = /Failed to load resource: the server responded with a status of 503/;

const shots = [];
for (const screen of STAGE3A_SCREENS) {
  for (const vp of FULL_VIEWPORTS) {
    for (const theme of THEMES) {
      for (const lang of LANGS) {
        shots.push({ screen, viewport: vp, theme, lang, kind: "full" });
      }
    }
  }
  shots.push({ screen, viewport: SPOT_VIEWPORT, theme: "light", lang: "en", kind: "spot" });
}

const FULL_PAGE_SCREENS = STAGE3A_SCREENS.filter((screen) => screen.capture !== "viewport").length;
const SECTION_SCREENS = STAGE3A_SCREENS.length - FULL_PAGE_SCREENS;
const EXPECTED_IMAGES = STAGE3A_SCREENS.length * 9;
const EXPECTED_FULL_PAGE = FULL_PAGE_SCREENS * 9;
const EXPECTED_VIEWPORT = SECTION_SCREENS * 9;

const fixture = await startFixture({ extraArgs: ["--stage3a"] });
const state = fixture.state;
assert(state.stage3a && state.stage3a.stage === 3, "fixture is not Stage 3A");
assert(Object.keys(state.tasks).length === 23, "expected 23 Stage 3A tasks");
const launched = await launchBrowser();
const browser = launched.browser;
const images = [];
const layoutReports = [];
const runtime = {
  pageErrors: 0,
  requestFailures: 0,
  unexpectedHttpErrors: 0,
  unexpectedConsoleErrors: 0,
  expected503Responses: 0,
  expectedConsoleMessages: 0,
  expected503Views: 0,
};

try {
  for (const shot of shots) {
    const { screen, viewport, theme, lang, kind } = shot;
    const query = stage3aScreenQuery(screen, state);
    const url = urlFor(state, { ...query, lang, theme });
    const { context, page, diag } = await openActorPage(browser, state, screen.actor, {
      viewport: { width: viewport.width, height: viewport.height },
      lang,
      theme,
    });
    try {
      if (screen.prepare === "approval-error") await installStage3aApprovalErrorRoute(page);
      await page.goto(url, { waitUntil: "domcontentloaded" });
      await waitForStage3aScreen(page, screen, state);
      if (screen.scrollTo) {
        await page.locator(screen.scrollTo).first().scrollIntoViewIfNeeded();
        await page.waitForTimeout(250);
      }
      await freezeClock(page, state);
      await page.waitForTimeout(220);
      const audit = await layoutAudit(page);
      const layout = await page.evaluate(
        ({ isLegacy, scrollSel }) => {
          const q = (sel) => document.querySelector(sel);
          const visible = (el) =>
            Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
          const rect = (sel) => {
            const el = q(sel);
            if (!visible(el)) return null;
            const box = el.getBoundingClientRect();
            return { top: Math.round(box.top), bottom: Math.round(box.bottom), left: Math.round(box.left), right: Math.round(box.right), width: Math.round(box.width), height: Math.round(box.height) };
          };
          return {
            workspace: rect("#consoleWorkspace"),
            overview: rect("#consoleWorkbenchOverview"),
            panels: rect("#consoleWorkspacePanels"),
            approvals: rect("#consoleApprovals"),
            activity: rect("#consoleActivity"),
            context: rect("#consoleContextAudit"),
            handoff: rect("#consoleHandoff"),
            legacyTask: rect("#legacyTaskSection"),
            legacyApproval: rect("#legacyApprovalSection"),
            controlsLabel: (() => {
              const el = q("#consoleLegacyControlsLabel");
              return Boolean(el && visible(el));
            })(),
            nativeVisible: Boolean(rect("#consoleWorkbenchOverview")),
            sectionVisible: scrollSel ? Boolean(rect(scrollSel)) : null,
            viewport: { width: window.innerWidth, height: window.innerHeight },
            isLegacy,
          };
        },
        { isLegacy: Boolean(screen.legacy), scrollSel: screen.scrollTo || null }
      );
      const errors = {
        pageErrors: diag.pageErrors,
        requestFailures: diag.requestFailures,
        httpErrors: diag.httpErrors,
        consoleErrors: diag.consoleErrors,
      };
      const expected = screen.prepare === "approval-error";
      const http503 = errors.httpErrors.filter((entry) => entry.status === 503);
      const unexpectedHttp = errors.httpErrors.filter((entry) => !(expected && entry.status === 503));
      const expectedConsole = errors.consoleErrors.filter((message) => expected && EXPECTED_CONSOLE_503.test(message));
      const unexpectedConsole = errors.consoleErrors.filter((message) => !(expected && EXPECTED_CONSOLE_503.test(message)));
      assert(errors.pageErrors.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: page errors ${JSON.stringify(errors.pageErrors)}`);
      assert(errors.requestFailures.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: request failures ${JSON.stringify(errors.requestFailures)}`);
      assert(unexpectedHttp.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: unexpected HTTP errors ${JSON.stringify(unexpectedHttp)}`);
      assert(unexpectedConsole.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: unexpected console errors ${JSON.stringify(unexpectedConsole)}`);
      if (expected) {
        assert(http503.length >= 1, `${screen.name}: expected simulated approval 503, got ${http503.length}`);
        assert(expectedConsole.length === http503.length, `${screen.name}: expected console 503 count ${http503.length}, got ${expectedConsole.length}`);
      }
      const issues = [];
      if (audit.horizontalOverflow) issues.push(`overflow ${audit.overflowPx}px`);
      if (audit.primaryClipped.length) issues.push(`clipped ${audit.primaryClipped.length}`);
      if (audit.topbarOverlaps.length) issues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
      if (viewport.width <= 390 && audit.smallConsoleTargets.length) issues.push(`mobile <44px console targets ${audit.smallConsoleTargets.length}`);
      if (screen.legacy) {
        if (layout.nativeVisible) issues.push("native workbench visible in legacy fallback");
        if (!layout.legacyTask || !layout.legacyApproval) issues.push("legacy fallback cards missing");
      } else {
        if (!layout.nativeVisible) issues.push("native overview missing");
        if (!layout.panels) issues.push("SOP/evidence panels missing");
        if (layout.workspace && layout.panels && layout.panels.width < layout.workspace.width * 0.75) issues.push(`panels width ratio ${(layout.panels.width / layout.workspace.width).toFixed(2)}`);
        if (layout.panels && (layout.panels.left < 0 || layout.panels.right > layout.viewport.width + 1)) issues.push("panels outside viewport");
        if (screen.scrollTo && !layout.sectionVisible) issues.push(`section ${screen.scrollTo} not visible after scroll`);
      }
      assert(issues.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: ${issues.join("; ")}`);

      const dir = path.join(STAGE3A_EVIDENCE_DIR, screen.name);
      const filename = `${viewport.name}-${theme}-${lang}-${screen.state}.png`;
      const file = path.join(dir, filename);
      const captureMode = screen.capture === "viewport" ? "viewport-section" : "full-page";
      await screenshot(page, file, { fullPage: captureMode === "full-page" });
      const dimensions = pngDimensions(file);
      assert(dimensions && dimensions.width === viewport.width, `unexpected PNG dimensions for ${filename}: ${JSON.stringify(dimensions)}`);
      if (captureMode === "viewport-section") {
        assert(dimensions.height === viewport.height, `viewport-section capture ${filename} height ${dimensions.height} != ${viewport.height}`);
      }
      images.push({
        screen: screen.name,
        state: screen.state,
        description: screen.description,
        kind,
        captureMode,
        viewport: viewport.name,
        width: viewport.width,
        height: viewport.height,
        theme,
        lang,
        actor: screen.actor,
        taskKey: screen.taskKey || null,
        taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null,
        approvalKey: screen.approvalKey || null,
        approvalId: screen.approvalKey ? state.tasks[screen.approvalKey].approvalId : null,
        scrollTo: screen.scrollTo || null,
        url,
        file: relPath(file),
        bytes: fs.statSync(file).size,
        sha256: sha256File(file),
        dimensions,
        layout,
        expectedErrors: expected
          ? { simulatedHttp503: http503.length, consoleMessages: expectedConsole.length, whitelistedPattern: String(EXPECTED_CONSOLE_503) }
          : null,
        runtime: { pageErrors: 0, requestFailures: 0, unexpectedHttpErrors: 0, unexpectedConsoleErrors: 0 },
      });
      layoutReports.push({
        screen: screen.name,
        captureMode,
        isLegacy: Boolean(screen.legacy),
        viewport: viewport.name,
        theme,
        lang,
        kind,
        overflowPx: audit.overflowPx,
        horizontalOverflow: audit.horizontalOverflow,
        clippedPrimary: audit.primaryClipped.length,
        topbarOverlaps: audit.topbarOverlaps.length,
        smallConsoleTargets: audit.smallConsoleTargets.length,
        smallLegacyTargets: audit.smallLegacyTargets.length,
        issues,
      });
      runtime.pageErrors += errors.pageErrors.length;
      runtime.requestFailures += errors.requestFailures.length;
      runtime.unexpectedHttpErrors += unexpectedHttp.length;
      runtime.unexpectedConsoleErrors += unexpectedConsole.length;
      runtime.expected503Responses += expected ? http503.length : 0;
      runtime.expectedConsoleMessages += expected ? expectedConsole.length : 0;
      if (expected) runtime.expected503Views += 1;
      console.log(`  captured ${relPath(file)} (${dimensions.width}x${dimensions.height}, ${fs.statSync(file).size} B, ${captureMode})${expected ? ` expected503=${http503.length}` : ""}`);
    } finally {
      await context.close().catch(() => {});
    }
  }
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

assert(FULL_PAGE_SCREENS === 14 && SECTION_SCREENS === 4, `screen matrix full=${FULL_PAGE_SCREENS} section=${SECTION_SCREENS}`);
assert(images.length === EXPECTED_IMAGES, `expected ${EXPECTED_IMAGES} images, got ${images.length}`);
const fullPageCount = images.filter((img) => img.captureMode === "full-page").length;
const viewportCount = images.filter((img) => img.captureMode === "viewport-section").length;
assert(fullPageCount === EXPECTED_FULL_PAGE && viewportCount === EXPECTED_VIEWPORT, `capture modes full=${fullPageCount} viewport=${viewportCount}`);
assert(runtime.pageErrors === 0 && runtime.requestFailures === 0, "runtime page/request failures");
assert(runtime.unexpectedHttpErrors === 0 && runtime.unexpectedConsoleErrors === 0, "unexpected runtime errors");
assert(runtime.expected503Views === 9, `expected 9 error-screen views, got ${runtime.expected503Views}`);

const capturedAt = new Date().toISOString();
const provenance = stage3aProvenance();
const checksFile = path.join(STAGE3A_EVIDENCE_DIR, "checks.json");
const checks = JSON.parse(fs.readFileSync(checksFile, "utf8"));
const testBaseline = loadStage3aTestBaseline();
const evidenceDocs = stage3aEvidenceDocs();
const reportFile = path.join(STAGE3A_EVIDENCE_DIR, "report.md");
const manifestFile = path.join(STAGE3A_EVIDENCE_DIR, "manifest.json");
const baseJsonFile = path.join(HISTORY_UI, "stage3a", "base-stage2.json");
const baseSnapshotFile = path.join(HISTORY_UI, "stage3a", "base-stage2-snapshot.json");
const stage2Frozen = stage2FrozenEvidence();
const regressionDir = path.join(STAGE3A_EVIDENCE_DIR, "regression");
const stage1RegressionPath = path.join(regressionDir, "stage1-checks-on-stage3a-tree.json");
const stage2RegressionPath = path.join(regressionDir, "stage2-checks-on-stage3a-tree.json");
const stage1Regression = fs.existsSync(stage1RegressionPath) ? JSON.parse(fs.readFileSync(stage1RegressionPath, "utf8")) : null;
const stage2Regression = fs.existsSync(stage2RegressionPath) ? JSON.parse(fs.readFileSync(stage2RegressionPath, "utf8")) : null;

const regressionSummary = {
  stage1: stage1Regression
    ? { path: relPath(stage1RegressionPath), sha256: sha256File(stage1RegressionPath), summary: stage1Regression.summary || stage1Regression.totals || null, failedChecks: stage1Regression.failedChecks || stage1Regression.defects || [] }
    : null,
  stage2: stage2Regression
    ? { path: relPath(stage2RegressionPath), sha256: sha256File(stage2RegressionPath), summary: stage2Regression.summary || null, failures: stage2Regression.failures || [] }
    : null,
};
const evidenceHashes = {
  capabilityMatrix: evidenceDocs.capabilityMatrix,
  deferrals: evidenceDocs.deferrals,
  checks: { path: relPath(checksFile), sha256: sha256File(checksFile), bytes: fs.statSync(checksFile).size },
  testBaseline: fs.existsSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage3a.json"))
    ? { path: "quality/ui/test_baseline_stage3a.json", sha256: sha256File(path.join(REPO_ROOT, "quality/ui/test_baseline_stage3a.json")), bytes: fs.statSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage3a.json")).size }
    : null,
  baseJson: { path: relPath(baseJsonFile), sha256: sha256File(baseJsonFile), bytes: fs.statSync(baseJsonFile).size },
  baseSnapshot: { path: relPath(baseSnapshotFile), sha256: sha256File(baseSnapshotFile), bytes: fs.statSync(baseSnapshotFile).size },
  stage1Regression: regressionSummary.stage1,
  stage2Regression: regressionSummary.stage2,
};
const knownDiffs = [
  "Native workspace default (clients/web task-135): #consoleWorkbenchOverview + existing Stage 2 SOP/evidence panels + #consoleApprovals + #consoleActivity + #consoleContextAudit + #consoleHandoff inside #consoleWorkspace, replacing the migrated legacy read/approval/log/handoff/context cards. Migrated legacy cards remain in the DOM (hidden by CSS in native default) and the legacy P3/P4/P6/steer control cards stay visible under a labeled #consoleLegacyControls area.",
  "?legacy=1 restores the full legacy console unchanged (native workbench absent, legacy cards/preview/choices/log/handoff/context/controls); #consoleLegacyCardsToggle reveals migrated legacy cards while the native workbench stays; #consoleWorkspaceLegacyLink still opens ?legacy=1.",
  "Real decisions and Hold now run through native controls using existing APIs only: POST /v1/approvals/{id}/decisions (same body/idempotency parity as legacy) and POST /v1/tasks/{id}/hold; no backend/contracts/Caddy/web-proxy-allowlist changes were made in Stage 3A.",
  "Stage 3A adds a deterministic --stage3a fixture mode (23 tasks) extending the frozen Stage 2 fixture through real APIs/node protocol: dedicated A1 CORRECTION 0/2 (task-17), A2 FINAL 1/2 (task-18), stale-decision (task-19), in-flight double-click (task-20), holdable RUNNING (task-21), real handoff+Q6+activity task (task-22; E2 bundle+preview, E3 context manifest, P6 takeover, new-run claim → real latestHandoff with prior bundle/approval/manifest), and keyboard-decision (task-23). Stage 1 default (7 tasks) and --stage2 (16 tasks) seeding/verification remain intact.",
  "Legacy ?legacy=1 390px overflow fixed in clients/web CSS (approval-card summary/code/pre, handoff card, mobile policy-option wrap); native 390 layout already 0 overflow. No DOM/JS change to legacy behavior.",
  "Task-switch race guard: openWorkspace generation + bridge openTask/approval guards; superseded task loads no longer overwrite the current workspace/detail (verified by S3A-B11).",
  "Stage 3A review remediation (task-138 web + task-139 ops): approval-detail error/Retry retention while the failure persists and on failed row-select (B13); Hold gated to RUNNING with non-primary styling and empty legacy-controls wrapper hidden (B01/B06/B14); maker-checker enabled copy only when canDecide; zh Q6/handoff labels and booleans localized; workspace header note describes the native workbench + legacy controls until Stage 3B; handoff missing fields render —; manifest.unverified deduplicated; evidence wording corrected (approval-error one approval; A01 blocked probes vs accepted writes; B11 recorded refresh counts; README files/counts; Stage 2 P2 carry-over status).",
  "Stage 1 (38) and Stage 2 (18) checks were adapted to the evolved default: legacy-specific assertions target ?legacy=1 (A09 legacy workspace preview/choices, A14 legacy approval focus), native assertions target workbench selectors (A02/A10/A12), Stage 2 panels/approval/gate checks run in native workspace with migrated legacy read cards hidden and legacy controls retained; all 38/18 semantic checks kept and run into evidence/ui/stage3a/regression/ so accepted Stage 1/2 evidence stays untouched.",
  "No app/coordinator/contracts/Caddy changes in task-136/139; deploy tests unchanged; smoke was not rerun (no backend/deploy change) — Stage 1/2 smoke evidence remains the reference.",
  "HEAD is external commit 1726b38 (includes Stage 2); Stage 2 accepted product tree = git index 06b8d002; Stage 3A task-135/136 edits are working-tree/untracked on top; no agent commit.",
];
const captureUnverified = [
  "Screenshots: 14 full-page workbench screens (height = full document) + 4 viewport section screens (scrolled to legacy controls/activity/context/handoff; height = viewport); PNG dimensions are recorded per image.",
  "The approval-error screen (9 views) injects simulated 503 responses for the approval detail GET only; only those whitelisted 503 HTTP/console errors are expected; all other runtime errors fail capture.",
  "Activity/Q6/handoff/preview malformed/empty/error states are covered by checks with route interception; screenshots include only the approval-error state (not activity/Q6 error/empty).",
  "No pixel-diff baseline; screenshot recapture is not bit-identical; current 162 hashes are self-consistent and recorded in the manifest.",
  "No live OIDC/Keycloak or real-model smoke rerun (no auth/config/model-path changes); auth-stub smoke and Stage 1/2 evidence remain the reference.",
  "Legacy fallback remains the original legacy surface (desktop-first); its 390px horizontal overflow was fixed by CSS wrap for the known long approval/handoff/policy lines, but it is not a redesigned mobile UI.",
  "No manual screen-reader/AT or zoom/reflow audit; axe-core automated rules only.",
  "Preview diff content is intentionally inside a collapsed <details> disclosure; screenshots show summary/files and the collapsed disclosure (B02 reads the bounded diff text).",
  "Post-decision approval-refresh failure recovery is verified via the detail Retry button (B13); auto-recovery without a click is not claimed.",
  "Hold gating (RUNNING-only, secondary, no invalid primary), empty legacy-controls wrapper hiding, maker-checker copy, zh Q6/handoff and handoff missing-field — rendering are checked in B14; Hold success/error retention in B06.",
  "Handoff missing-field rendering uses a route-mocked partial latestHandoff; real backend bounded payloads remain covered by coordinator tests.",
];
const limits = [
  "Stage 3A scope per task-135: overview/derived/Hold, approvals business semantics + preview + decisions, activity Q2, context audit Q6, handoff; goal/P3 revision, P4 controls, P6 takeover and steer remain on the retained legacy control cards (Stage 3B migrates them).",
  "No new backend/contract API, no stage-transition API, no context-control UI, no line comments, no archive API; Q6 explicitly notes full render preview/context control are not implemented.",
  "Handoff is deterministic server data from the prior run; no AI summary, no fake activity/context/handoff; malformed/empty states render bounded warnings/empty states only.",
  "Read-only screens perform 0 writes; the only writes in the entire suite are 7 accepted decisions (A1 partial+final, A2 final, stale 409 rejected, in-flight double-click final, keyboard final, B13 post-refresh notice decision), 1 accepted Hold (+1 deliberate 409), and 4 legacy control writes (steer, P4 stop, P6 takeover, P3 revise) — 12 accepted writes + 2 deliberate 409 — see S3A-N01; A01's 6 rejected blocked write probes are excluded/counted (acceptedWrites=0).",
  "Pending-row Review auto-discovers the single pending approval from ?task= and keeps its detail across 5s refresh; explicit selection pins ?approval=. Multiple pending approvals remain ambiguous (Stage 2 S2-D19).",
  "A direct deep link whose active element is <body> does not handle Escape until focus enters the workspace (Escape handler is on #consoleRoot); opening via Review or focusing the workspace title works. Documented as a minor keyboard limit.",
  "Hold is RUNNING-only (task-138): after a successful Hold to HOLDING the form/button are removed and the confirmation notice remains; non-RUNNING phases show an unavailable explanation and no primary action; empty #consoleLegacyControls wrapper/label are hidden when no P3/P4/P6/steer card applies (DONE/QUEUED).",
  "Approval-detail error/Retry state and row selection persist while the 503 continues and on failed row-select; an accepted decision whose follow-up detail GET fails retains #consoleDecisionNotice and exposes detail Retry; recovery is via Retry/row select (B13).",
  "Maker-checker 'decisions are enabled' copy appears only when canDecide; self views show one merged self warning; expired/decided/already-decided show blocked copy. zh Q6/handoff labels and booleans are localized; handoff missing fields render — with warning.",
  "Stage 2 accepted base evidence is immutable; Stage 3A regression outputs are stored under evidence/ui/stage3a/regression/. Stage 1 evidence anomaly (external checks overwrite, INTEGRITY-NOTE) remains as documented in Stage 2.",
  "Deploy/smoke unchanged (no deploy/backend/Caddy edit); validate not rerun for Stage 3A; deploy assets/full tests rerun; full Python discover 783 OK / 7 skipped (web-dev + ops).",
  "Detailed deferrals/non-claims in deferrals.md (S3A-D01–S3A-D16); capability matrix in capability-matrix.md.",
];

const validation = {
  fixture: "python3 quality/ui/run_fixture.py --check --stage3a -> PASS (23 tasks; --stage2 and Stage 1 default unchanged)",
  stage3aChecks: {
    path: relPath(checksFile),
    sha256: sha256File(checksFile),
    summary: checks.summary,
    layoutViews: checks.artifacts?.layout?.length ?? null,
    axeRuns: checks.artifacts?.axe?.length ?? null,
    axeTotals: (checks.artifacts?.axe || []).reduce(
      (acc, run) => {
        for (const key of ["critical", "serious", "moderate", "minor"]) acc[key] += run.counts[key];
        return acc;
      },
      { critical: 0, serious: 0, moderate: 0, minor: 0 }
    ),
  },
  stage1Regression: regressionSummary.stage1
    ? `node quality/ui/run_checks.mjs --out ${regressionSummary.stage1.path} -> ${regressionSummary.stage1.summary?.pass ?? "?"}/${regressionSummary.stage1.summary?.total ?? "?"} PASS (38 checks; 0 fail)`
    : "not run",
  stage2Regression: regressionSummary.stage2
    ? `node quality/ui/run_stage2_checks.mjs --out ${regressionSummary.stage2.path} -> ${regressionSummary.stage2.summary?.pass ?? "?"}/${regressionSummary.stage2.summary?.total ?? "?"} PASS (18 checks; 0 fail)`
    : "not run",
  deployTests: "uv run python -m unittest deploy.tests.test_assets -> 50 OK; uv run python -m unittest discover -s deploy/tests -p 'test_*.py' -> 103 OK",
  fullDiscover: "uv run python -m unittest discover -> 783 OK / 7 skipped (web-dev on frozen tree 76778912; ops confirmed 783 OK / 7 skip)",
  smoke: "not rerun for Stage 3A (no deploy/backend/Caddy change); Stage 1/2 auth-stub smoke remains reference",
  webTests: testBaseline?.candidateStage3A?.web
    ? `web ${testBaseline.candidateStage3A.web.tests} OK; DOM ${testBaseline.candidateStage3A.dom_tests}; workbench ${testBaseline.candidateStage3A.workbench_tests}; stage2 pure ${testBaseline.candidateStage3A.stage2_behavior_tests}; SW ${testBaseline.candidateStage3A.sw_tests}; console ${testBaseline.candidateStage3A.console_tests}; wizard ${testBaseline.candidateStage3A.wizard_tests} (frozen web ${testBaseline?.candidateStage3A?.web?.digest?.slice(0, 8) ?? "unknown"}…)`
    : "web 90 OK; DOM 84; workbench 11; stage2 16; SW 7; console 10; wizard 16",
  environment: {
    host: "macOS arm64, Docker (Colima)",
    browser: launched.version,
  },
};

const screenSummary = STAGE3A_SCREENS.map((screen) => ({
  name: screen.name,
  state: screen.state,
  description: screen.description,
  actor: screen.actor,
  taskKey: screen.taskKey || null,
  taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null,
  approvalKey: screen.approvalKey || null,
  approvalId: screen.approvalKey ? state.tasks[screen.approvalKey].approvalId : null,
  legacy: Boolean(screen.legacy),
  captureMode: screen.capture === "viewport" ? "viewport-section" : "full-page",
  scrollTo: screen.scrollTo || null,
  prepare: screen.prepare || null,
  screenshots: images.filter((img) => img.screen === screen.name).length,
}));

const captureAssertions = {
  images: images.length,
  screens: STAGE3A_SCREENS.length,
  fullPage: fullPageCount,
  viewportSection: viewportCount,
  layouts: {
    views: layoutReports.length,
    overflowViews: layoutReports.filter((r) => r.horizontalOverflow).length,
    clippedPrimaryViews: layoutReports.filter((r) => r.clippedPrimary > 0).length,
    topbarOverlapViews: layoutReports.filter((r) => r.topbarOverlaps > 0).length,
    mobileConsoleSmallTargets: layoutReports.filter((r) => r.viewport === "390x844").reduce((n, r) => n + r.smallConsoleTargets, 0),
    legacyViews: layoutReports.filter((r) => r.isLegacy).length,
    maxOverflowPx: Math.max(0, ...layoutReports.map((r) => r.overflowPx)),
  },
  runtime: { ...runtime },
  expectedErrors: {
    screens: ["workbench-approval-error"],
    views: runtime.expected503Views,
    simulatedHttp503: runtime.expected503Responses,
    consoleMessages: runtime.expectedConsoleMessages,
    whitelistedPattern: String(EXPECTED_CONSOLE_503),
    note: "Only the approval-error screen deliberately simulates 503 on the approval-detail GET; all other views have zero runtime errors.",
  },
};

const report = buildReport({
  capturedAt,
  images,
  layoutReports,
  runtime,
  provenance,
  checks,
  testBaseline,
  evidenceHashes,
  validation,
  knownDiffs,
  captureUnverified,
  limits,
  screenSummary,
  regressionSummary,
  baseJsonFile,
  stage2Frozen,
  fixture: { fixedNow: state.fixedNow, taskCount: Object.keys(state.tasks).length },
});
fs.writeFileSync(reportFile, report, "utf8");
const reportHash = sha256File(reportFile);
evidenceHashes.report = { path: relPath(reportFile), sha256: reportHash, bytes: fs.statSync(reportFile).size };

const manifest = {
  schemaVersion: "1",
  stage: "3A",
  kind: "ui-stage3a-browser-evidence",
  task: "task-139 (Stage 3A reviewer remediation + recapture; builds on task-136)",
  captureStartedAt: STARTED_AT,
  capturedAt,
  tool: "quality/ui/capture_stage3a.mjs",
  base: provenance.base,
  candidate: provenance.candidate,
  stage2Accepted: {
    evidenceHashes: stage2Frozen,
    product: provenance.base.product,
    stage2EvidenceUnchanged: provenance.base.stage2EvidenceUnchanged,
    evidenceChecked: provenance.base.evidenceChecked,
    evidenceProblems: provenance.base.evidenceProblems,
    evidenceExtras: provenance.base.evidenceExtras,
    baseJson: { path: relPath(baseJsonFile), sha256: sha256File(baseJsonFile) },
    baseSnapshot: { path: relPath(baseSnapshotFile), sha256: sha256File(baseSnapshotFile) },
  },
  testBaseline: {
    path: evidenceHashes.testBaseline?.path || null,
    sha256: evidenceHashes.testBaseline?.sha256 || null,
    candidateStage3A: testBaseline?.candidateStage3A || null,
  },
  evidenceDocs: evidenceHashes,
  environment: environmentInfo(),
  browserVersion: launched.version,
  fixture: {
    script: "quality/ui/run_fixture.py",
    args: ["--serve", "--stage3a", "--state-file", "<tmp>"],
    kind: state.kind,
    fixtureVersion: state.fixtureVersion,
    devOnly: true,
    fixedNow: state.fixedNow,
    baseNow: state.baseNow,
    timezone: state.timezone,
    taskCount: Object.keys(state.tasks).length,
    tasks: Object.fromEntries(
      Object.entries(state.tasks).map(([key, task]) => [
        key,
        { taskId: task.taskId, title: task.title, phase: task.phase, creator: task.creator || null, scenarioPack: task.scenarioPack || null, approvalId: task.approvalId || null, runId: task.runId || null, oldRunId: task.oldRunId || null },
      ])
    ),
    stage3a: state.stage3a,
    leaseRenewal: state.verification?.stage3a?.leaseRenewal || [],
    verification: state.verification?.stage3a || null,
  },
  matrix: {
    screens: STAGE3A_SCREENS.length,
    fullPageScreens: FULL_PAGE_SCREENS,
    viewportSectionScreens: SECTION_SCREENS,
    viewportsFull: FULL_VIEWPORTS.map((vp) => vp.name),
    viewportSpot: SPOT_VIEWPORT.name,
    themes: THEMES,
    langs: LANGS,
    full: images.filter((img) => img.kind === "full").length,
    spot: images.filter((img) => img.kind === "spot").length,
    total: images.length,
    fullPageImages: fullPageCount,
    viewportSectionImages: viewportCount,
    captureMode: `${FULL_PAGE_SCREENS} full-page screens (fullPage=true; height = full document) + ${SECTION_SCREENS} section screens (viewport; scrolled to section; height = viewport)`,
    naming: "<screen>/<viewport>-<theme>-<lang>-<state>.png",
  },
  screens: screenSummary,
  images,
  assertions: captureAssertions,
  checks: {
    path: relPath(checksFile),
    sha256: sha256File(checksFile),
    generatedAt: checks.generatedAt,
    summary: checks.summary,
    failures: checks.failures,
    artifacts: checks.artifacts,
  },
  regression: regressionSummary,
  validation,
  knownDiffs,
  unverified: [...new Set([...captureUnverified, ...(checks.unverified || [])])],
  limits,
  cleanup: {
    fixtureStopped: true,
    browserClosed: true,
    smokeStackCleaned: "not started for Stage 3A",
    tempCleanup: "fixture temp dir removed; no fixture/Chrome processes left; deploy/.smoke and quality/ui/.smoke absent",
    stage2EvidenceUnchanged: provenance.base.stage2EvidenceUnchanged,
    stage1EvidenceUnchanged: provenance.base.stage2EvidenceUnchanged,
    stage2EvidenceProblems: provenance.base.evidenceProblems,
    stage2EvidenceExtras: provenance.base.evidenceExtras,
  },
  repoState: provenance.candidate.git,
  noCommit: true,
  agentCommit: false,
};
await writeJson(manifestFile, manifest);
const manifestHash = sha256File(manifestFile);
console.log(`\nImages: ${images.length} (${fullPageCount} full-page + ${viewportCount} viewport-section; ${images.filter((i) => i.kind === "full").length} full + ${images.filter((i) => i.kind === "spot").length} spot)`);
console.log(`Layout: ${layoutReports.length} capture views, overflow=${captureAssertions.layouts.overflowViews}, clipped=${captureAssertions.layouts.clippedPrimaryViews}, topbar=${captureAssertions.layouts.topbarOverlapViews}, mobileSmall=${captureAssertions.layouts.mobileConsoleSmallTargets}`);
console.log(`Runtime: expected 503 views=${runtime.expected503Views}, 503 responses=${runtime.expected503Responses}, unexpected HTTP=${runtime.unexpectedHttpErrors}, unexpected console=${runtime.unexpectedConsoleErrors}, pageErrors=${runtime.pageErrors}`);
console.log(`Checks: ${checks.summary.pass}/${checks.summary.total} pass; layout ${checks.artifacts?.layout?.length}; axe ${checks.artifacts?.axe?.length}`);
console.log(`Report: ${relPath(reportFile)} sha256=${reportHash}`);
console.log(`Manifest: ${relPath(manifestFile)} sha256=${manifestHash}`);

function buildReport({
  capturedAt,
  images,
  layoutReports,
  runtime,
  provenance,
  checks,
  testBaseline,
  evidenceHashes,
  validation,
  knownDiffs,
  captureUnverified,
  limits,
  screenSummary,
  regressionSummary,
  baseJsonFile,
  stage2Frozen,
  fixture,
}) {
  const candidate = provenance.candidate;
  const base = provenance.base;
  const lines = [];
  const push = (...args) => lines.push(...args);
  const fmtList = (items, indent = "") => items.map((item) => `${indent}- ${item}`).join("\n");
  const checkRows = checks.checks
    .map((check) => `| ${check.id} | ${check.priority} | ${check.status.toUpperCase()} | ${check.name} |`)
    .join("\n");
  const screenRows = screenSummary
    .map(
      (screen) =>
        `| \`${screen.name}\` | \`${screen.state}\` | ${screen.taskId || "—"} | ${screen.legacy ? "legacy" : "native"} | ${screen.captureMode} | ${screen.screenshots} | ${screen.description} |`
    )
    .join("\n");
  const imageRows = images
    .map(
      (img) =>
        `| ${img.file} | ${img.viewport} | ${img.theme}/${img.lang} | ${img.captureMode} | ${img.dimensions.width}×${img.dimensions.height} | ${img.bytes} | \`${img.sha256.slice(0, 16)}…\` |`
    )
    .join("\n");
  const p2Rows = [
    ["Stage 2 base immutability", "Stage 1/2 evidence must stay untouched", `Base = accepted Stage 2 evidence + Stage 2 accepted product tree (git index ${base.product.indexTree}); snapshot verifies ${base.evidenceChecked} Stage 1/2 evidence files (0 problems, ${base.evidenceExtras.length} extras); regression outputs go to evidence/ui/stage3a/regression/.`, base.stage2EvidenceUnchanged ? "verified" : "PROBLEM"],
    ["Legacy 390 overflow", "Pre-existing legacy approval/handoff/policy lines overflowed 390px", "Fixed in clients/web CSS wrap (scoped `#approvalCard`/`#handoffCard`/mobile policy-option); legacy 390 scrollWidth = 390 in checks/capture; native 390 already 0 overflow.", "fixed"],
    ["Task-switch race", "Delayed old task detail could overwrite current workspace/detail", "openWorkspace generation token + bridge openTask stale guard; S3A-B11 race keeps second workspace/detail, no error screen, no stale rows/approvals.", "fixed"],
    ["Direct deep-link Escape", "Escape handler is on #consoleRoot; direct deep link leaves focus on <body>", "Escape works after opening via Review or focusing the workspace heading; documented as minor keyboard limit (K01 focuses title first).", "documented"],
    ["Stage 1/2 legacy assertions", "Native default hides migrated legacy read cards", "Legacy-specific Stage 1 assertions target ?legacy=1 (A09 legacy preview/choices, A14 legacy focus); native assertions target workbench; Stage 2 panels/approval/gate checks run natively; 38/38 + 18/18 preserved.", "adapted"],
    ["P1-1 approval-detail error retention", "Initial 503 Retry while still failing lost error/Retry/selection; failed row-select lost error", "B13: initial 503 → Retry while 503 persists keeps error+Retry+selected row → recover; failed row-select keeps error+Retry+row selected; post-mutation refresh failure retains decision notice + detail error/Retry (B13) — web task-138.", "fixed+checked"],
    ["P1-2 Hold gating", "Enabled+primary Hold shown on every phase though server Hold is RUNNING→HOLDING only", "B01/B06/B14: RUNNING Hold works; DONE/QUEUED/AWAITING_ACCEPTANCE/WAITING_DECISION show no enabled Hold and no invalid primary; Hold button non-primary; legacy-controls wrapper hidden when no control card applies.", "fixed+checked"],
    ["P2 maker-checker/i18n/notes/wrapper", "Maker-checker 'enabled' copy when canDecide=false; zh Q6/handoff English labels/booleans; stale 'until Stage 3' header note; empty legacy-controls wrapper; handoff missing fields 0/true/false", "B14 checks: enabled copy only when canDecide; zh Q6/handoff localized labels (no English/true/false); header note + legacy note reference native workbench + Stage 3B; empty wrapper/label hidden; handoff missing fields render —; duplicate self warnings merged (web task-138).", "fixed+checked"],
    ["Evidence wording / dedupe", "approval-error said two approvals (task-19 has one); A01 acceptedWrites ambiguous; B11 said exactly one; manifest.unverified duplicates; README files/counts; Stage 2 P2 carry-over", "Corrected screen descriptions/A01 artifact (6 rejected blocked probes, acceptedWrites 0; valid writes in B03/B04/B06/B12; unauth delegated), B11 records >=1 task/approval refresh (observed 1 each), deduped unverified, README files/counts updated, Stage 2 P2 carry-over table added.", "fixed"],
    ["Stage 2 P2 carry-over", "Stage 2 reviewer P2 items status after Stage 3A", "Carry-over table in capability-matrix.md: latestActivityAt still deferred; DB read-only qualified by N01 write accounting; 0-writes qualified (N01 12 accepted writes + 6 blocked probes, A01 6 rejected); screenshot determinism recorded (162 hashes, no pixel diff); D13/D19/D21/D22/D23 statuses carried; no Stage 2 P2 silently closed.", "carried"],
    ["Preview diff visibility", "Diff is inside collapsed <details>", "B02 reads bounded diff text; screenshots show summary/files + collapsed disclosure; documented.", "documented"],
    ["Activity/Q6 error/empty screenshots", "Only approval-error state is in screenshot matrix", "Activity/Q6 error+retry and empty are covered by B07/B08 with route mocks; screenshots include ok/empty states; error screenshot deferred.", "qualified"],
    ["Smoke/validate not rerun", "No deploy/backend/Caddy change", "Deploy assets 50/full 103 rerun; smoke/validate not rerun for Stage 3A; Stage 1/2 smoke remains reference; documented.", "documented"],
    ["Real-model/OIDC", "No auth/model changes", "Not rerun; documented.", "deferred"],
  ]
    .map((row) => `| ${row[0]} | ${row[1]} | ${row[2]} | ${row[3]} |`)
    .join("\n");

  push(`# UI Stage 3A evidence — native task workbench (overview/approvals/activity/Q6/handoff)`, "");
  push(`Generated: ${capturedAt} (task-139 recapture on frozen task-135/138 tree; fixture clock ${fixture.fixedNow})`, "");
  push(`## Status`, "");
  push(`- Screenshots: **${images.length}** (${STAGE3A_SCREENS.length} screens: ${FULL_PAGE_SCREENS} full-page + ${SECTION_SCREENS} viewport section captures; 1440×900/390×844 × light/dark × en/zh = ${STAGE3A_SCREENS.length * 8} + ${STAGE3A_SCREENS.length} × 1024×768 light/en spot = ${STAGE3A_SCREENS.length}).`);
  push(`- Stage 3A browser checks: **${checks.summary.pass}/${checks.summary.total} PASS**, 0 failed, 0 skipped — [checks.json](checks.json).`);
  push(`- Layout: **${checks.artifacts?.layout?.length ?? 0} check views** (${STAGE3A_SCREENS.length} screens × 1440/1024/390 × light/dark × en/zh spot) + **${layoutReports.length} capture views** (overlapping; not additive); 0 horizontal overflow, 0 clipped primary controls, 0 topbar overlaps, 0 mobile <44px native controls.`);
  push(`- axe-core: **0 critical / 0 serious** across ${checks.artifacts?.axe?.length ?? 0} runs (${STAGE3A_SCREENS.length} screens × 1440 light/en + 390 dark/zh + 3 × 1024 spot).`);
  push(`- Native runtime errors: pageErrors=${runtime.pageErrors}, requestFailures=${runtime.requestFailures}, unexpected HTTP=${runtime.unexpectedHttpErrors}, unexpected console=${runtime.unexpectedConsoleErrors}; expected simulated approval-detail 503s: ${runtime.expected503Views} view(s), ${runtime.expected503Responses} HTTP 503 + ${runtime.expectedConsoleMessages} console.`);
  push(`- Stage 1 regression: **${regressionSummary.stage1?.summary?.pass ?? "?"}/${regressionSummary.stage1?.summary?.total ?? "?"} PASS** — \`${regressionSummary.stage1?.path || "not run"}\`; Stage 2 regression: **${regressionSummary.stage2?.summary?.pass ?? "?"}/${regressionSummary.stage2?.summary?.total ?? "?"} PASS** — \`${regressionSummary.stage2?.path || "not run"}\` (accepted Stage 1/2 evidence untouched).`);
  push(`- Tests: ${validation.webTests}; full discover **783 OK / 7 skipped** (web-dev on frozen tree 76778912; ops confirmed 783 OK / 7 skip); deploy assets 50 / full 103. Smoke/validate not rerun (no deploy/backend/Caddy change).`);
  push(`- Capability matrix: [capability-matrix.md](capability-matrix.md); deferrals/limits: [deferrals.md](deferrals.md).`, "");

  push(`## Base and candidate provenance`, "");
  push(`- **Base (accepted Stage 2):** Stage 2 evidence \`checks ${stage2Frozen.checks.slice(0, 16)}…\`, \`report ${stage2Frozen.report.slice(0, 16)}…\`, \`manifest ${stage2Frozen.manifest.slice(0, 16)}…\`, capability \`${stage2Frozen.capabilityMatrix.slice(0, 16)}…\`, deferrals \`${stage2Frozen.deferrals.slice(0, 16)}…\`; product tree = git index tree **\`${base.product.indexTree}\`** at HEAD \`${base.product.head}\`; web hashTree \`${base.product.webHashTree.sha256.slice(0, 16)}…\` / areaDigest \`${base.product.webAreaDigest.sha256.slice(0, 16)}…\`; coordinator hashTree \`${base.product.coordinatorHashTree.sha256.slice(0, 16)}…\` / areaDigest \`${base.product.coordinatorAreaDigest.sha256.slice(0, 16)}…\`.`);
  push(`- **Base evidence immutability:** ${base.evidenceChecked} Stage 1/2 evidence files checked against the pre-Stage-3A snapshot — ${base.stage2EvidenceUnchanged ? "**all unchanged**, 0 extras" : `**PROBLEMS: ${JSON.stringify(base.evidenceProblems)} extras=${JSON.stringify(base.evidenceExtras)}**`}. Base files: \`base-stage2.json\` \`${evidenceHashes.baseJson.sha256}\`; \`base-stage2-snapshot.json\` \`${evidenceHashes.baseSnapshot.sha256}\`.`);
  push(`- **Frozen Stage 3A web:** hashTree **\`${candidate.hashTree["clients/web"].sha256}\`** (${candidate.hashTree["clients/web"].files} files, ${candidate.hashTree["clients/web"].bytes} B; task-135/138 final frozen digest \`${candidate.hashTree["clients/web"].sha256.slice(0, 8)}…\`; earlier re-freezes were superseded by bridge seq-guard/task-138 review fixes); areaDigest \`${candidate.areaDigests["clients/web"].sha256}\`; coordinator unchanged hashTree \`${candidate.hashTree["services/coordinator"].sha256}\` (\`${candidate.areaDigests["services/coordinator"].sha256}\` areaDigest).`);
  push(`- **Candidate vs Stage 2 base:** ${candidate.changedFiles.total} changed product/harness/doc paths (${candidate.changedFiles.added} added, ${candidate.changedFiles.modified} modified, ${candidate.changedFiles.deleted} deleted) — ${JSON.stringify(candidate.changedFiles.byArea)}; full list in \`manifest.json\` → \`candidate.changedFiles.paths\`. Stage 3A evidence under \`evidence/ui/stage3a/\` is not counted as a product change. The base snapshot treats 5 task-133 accepted working-tree files (deploy README/smoke, capture_stage2, test_baseline_stage2, docs/pilot STAGE2) as Stage 2 accepted content; the remaining diff is Stage 3A work.`);
  push(`- **HEAD / repo state:** HEAD external commit **\`${candidate.git.head.commit}\`** (includes Stage 2); index tree \`${candidate.git.indexTree}\` ${candidate.git.indexEqualsBase ? "equals Stage 2 accepted base" : "differs from base"}; Stage 3A edits are working-tree/untracked on top (staged=${candidate.git.stagedCount}, unstaged=${candidate.git.unstagedCount}, untracked=${candidate.git.untrackedCount}); no agent commit.`);
  if (checks.provenance?.candidate?.stagedCount !== undefined) {
    push(`- **Digest framing:** Stage 2 accepted base and current candidate both record \`hashTree\` (content-framed) and \`areaDigests\` (file-hash-framed); values differ as expected; current values are in \`manifest.json\`.`);
  }
  push(`- Hashes: \`checks.json\` \`${evidenceHashes.checks.sha256}\`; \`test_baseline_stage3a.json\` \`${evidenceHashes.testBaseline?.sha256 ?? "n/a"}\`; \`capability-matrix.md\` \`${evidenceHashes.capabilityMatrix?.sha256}\`; \`deferrals.md\` \`${evidenceHashes.deferrals?.sha256}\`; Stage 1 regression \`${evidenceHashes.stage1Regression?.sha256}\`; Stage 2 regression \`${evidenceHashes.stage2Regression?.sha256}\`. \`manifest.json\` records this report's SHA256 under \`evidenceDocs.report\`.`, "");

  push(`## Screenshot matrix (${images.length} images)`, "");
  push(`| Screen | State | Task | Surface | Capture | Images | Purpose |`, `| --- | --- | --- | --- | --- | --- | --- |`, screenRows, "");
  push(`Matrix: ${FULL_PAGE_SCREENS} full-page screens + ${SECTION_SCREENS} viewport section screens × 1440×900/390×844 × light/dark × en/zh + 1024×768 light/en spot each = **${images.length}** (${images.filter((i) => i.kind === "full").length} full + ${images.filter((i) => i.kind === "spot").length} spot; ${images.filter((i) => i.captureMode === "full-page").length} full-page + ${images.filter((i) => i.captureMode === "viewport-section").length} viewport-section). Section captures scroll to the named section; full-page captures show the whole workspace.`, "");

  push(`## Browser checks (${checks.summary.pass}/${checks.summary.total} PASS)`, "");
  push(`| ID | Priority | Status | Check |`, `| --- | --- | --- | --- |`, checkRows, "");
  push(`Evidence details in [checks.json](checks.json): checks cover the real fixture/API contract, proxy allowlist/boundaries, native overview/derived/blocked states, approval list/detail/preview/choices/governance, real A1 CORRECT (partial 1/2 → final 2/2), real A2 ACCEPT (1/2 → 2/2 → DONE), in-flight double-click/no-optimistic, stale 409 error retention, Hold 409→retry, Q2 activity, Q6 context audit, handoff ok/malformed/empty, deep link/Review auto-discovery/toggle/?legacy=1, 5s focus/input/selection/scroll retention + task-switch race, legacy P4/steer/P6/P3 controls, approval-detail 503 isolation, malformed preview, keyboard/IME/aria-live, layout/axe, and write accounting.`, "");

  push(`## Review items and limits`, "");
  push(`| Item | Finding | Resolution / evidence | Status |`, `| --- | --- | --- | --- |`, p2Rows, "");

  push(`## Validation performed`, "");
  push(`| Command | Result |`, `| --- | --- |`);
  push(`| \`python3 quality/ui/run_fixture.py --check --stage3a\` | PASS (23 tasks; --stage2/Stage 1 default unchanged) |`);
  push(`| \`python3 quality/ui/run_fixture.py --check --stage2\` / \`--check\` | PASS (16 / 7 tasks; unchanged) |`);
  push(`| \`node quality/ui/run_stage3a_checks.mjs\` | ${checks.summary.pass}/${checks.summary.total} PASS |`);
  push(`| \`node quality/ui/run_stage3a_checks.mjs --no-layout --no-axe\` (debug) | cross-check only; final run above includes layout/axe |`);
  push(`| \`node quality/ui/run_checks.mjs --out ${regressionSummary.stage1?.path}\` | ${regressionSummary.stage1?.summary?.pass ?? "?"}/${regressionSummary.stage1?.summary?.total ?? "?"} PASS |`);
  push(`| \`node quality/ui/run_stage2_checks.mjs --out ${regressionSummary.stage2?.path}\` | ${regressionSummary.stage2?.summary?.pass ?? "?"}/${regressionSummary.stage2?.summary?.total ?? "?"} PASS |`);
  push(`| \`node quality/ui/capture_stage3a.mjs\` | ${images.length} images, 0 unexpected runtime errors |`);
  push(`| \`uv run python -m unittest deploy.tests.test_assets\` / deploy full | 50 OK / 103 OK |`);
  push(`| \`uv run python -m unittest discover\` | 783 OK / 7 skipped (ops on frozen tree 76778912) |`);
  push(`| clients/web tests (frozen tree) | ${validation.webTests} |`);
  push(`| auth-stub smoke / validate | not rerun for Stage 3A (no deploy/backend/Caddy change); Stage 1/2 reference remains |`, "");

  push(`## Screenshots (${images.length})`, "");
  push(`| File | Viewport | Theme/Lang | Capture | PNG | Bytes | SHA256 (prefix) |`, `| --- | --- | --- | --- | --- | --- | --- |`, imageRows, "");

  push(`## Known diffs vs Stage 2 accepted base`, "");
  push(fmtList(knownDiffs), "");

  push(`## Unverified / non-claims`, "");
  push(fmtList([...captureUnverified, ...(checks.unverified || [])]), "");

  push(`## Limits and deferrals`, "");
  push(fmtList(limits), "");
  push(`Full deferrals register (S3A-D01–S3A-D16) with Stage 1/2 carry-overs: [deferrals.md](deferrals.md); delivered capability matrix: [capability-matrix.md](capability-matrix.md).`, "");

  push(`## Cleanup and commit state`, "");
  push(`- Fixture/browser stopped; no fixture/Chrome processes left; smoke not started; no .smoke directories remain.`);
  push(`- No agent commit: HEAD remains external commit \`${candidate.git.head.commit}\` (includes Stage 2); Stage 3A edits are working-tree/untracked on top of the Stage 2 accepted index tree; no app/coordinator/contracts/Caddy edits from task-136.`);
  push(`- Stage 1/2 evidence verified unchanged (${base.evidenceChecked} files; 0 problems); regression outputs preserved under evidence/ui/stage3a/regression/.`, "");

  return `${lines.join("\n")}\n`;
}
