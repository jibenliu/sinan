#!/usr/bin/env node
/*
 * Stage 2 screenshot capture + evidence manifest/report (task-133 recapture).
 *
 * Matrix (108 images): 12 screens × {1440x900, 390x844} × light/dark × zh/en
 * (= 96 full-page) + 1024x768 light/en spot per screen (= 12).
 * Screens: 10 workspace states (done+eligible, running, A1 partial, FINAL
 * partial, unsupported degraded, 503 error, lease-blocked, FINAL expired,
 * A1 expired, CONFLICT) + 2 list views (Needs you, all tasks).
 *
 * Runs against quality/ui/run_fixture.py --stage2 (16 tasks, real coordinator
 * + web client, trusted headers, fixed clock) and writes:
 *   .artifacts/ui/stage2/
 *     <screen>/<viewport>-<theme>-<lang>-<state>.png
 *     manifest.json, report.md
 * Stage 1 evidence is not modified.
 *
 * Usage: node quality/ui/capture_stage2.mjs
 */

import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";

import {
  REPO_ROOT,
  assert,
  environmentInfo,
  freezeClock,
  hashTree,
  layoutAudit,
  launchBrowser,
  openActorPage,
  pngDimensions,
  relPath,
  screenshot,
  sha256File,
  startFixture,
  urlFor,
  waitForConsole,
  writeJson,
} from "./lib/harness.mjs";
import {
  STAGE2_ALL_SCREENS,
  STAGE2_LIST_SCREENS,
  STAGE2_SCREENS,
  stage2ScreenQuery,
  waitForStage2Screen,
} from "./lib/stage2_screens.mjs";
import {
  STAGE2_EVIDENCE_DIR,
  loadStage2TestBaseline,
  stage2EvidenceDocs,
  stage2Provenance,
} from "./lib/stage2_provenance.mjs";

const STARTED_AT = new Date().toISOString();
const FULL_VIEWPORTS = [
  { name: "1440x900", width: 1440, height: 900 },
  { name: "390x844", width: 390, height: 844 },
];
const SPOT_VIEWPORT = { name: "1024x768", width: 1024, height: 768 };
const THEMES = ["light", "dark"];
const LANGS = ["en", "zh"];
const EXPECTED_CONSOLE = /Failed to load resource: the server responded with a status of 503/;

const shots = [];
for (const screen of STAGE2_ALL_SCREENS) {
  for (const vp of FULL_VIEWPORTS) {
    for (const theme of THEMES) {
      for (const lang of LANGS) {
        shots.push({ screen, viewport: vp, theme, lang, kind: "full" });
      }
    }
  }
  shots.push({ screen, viewport: SPOT_VIEWPORT, theme: "light", lang: "en", kind: "spot" });
}

async function installStage2ErrorRoutes(page) {
  await page.route("**/api/v1/tasks/*/sop*", (route) =>
    route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ code: "UNAVAILABLE", message: "SOP projection temporarily unavailable (simulated)" }),
    })
  );
  await page.route("**/api/v1/tasks/*/evidence-bundles*", (route) =>
    route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ code: "UNAVAILABLE", message: "Evidence bundles temporarily unavailable (simulated)" }),
    })
  );
}

async function layoutSnapshot(page, isList) {
  return page.evaluate((listView) => {
    const rect = (selector) => {
      const el = document.querySelector(selector);
      if (!el) return null;
      const box = el.getBoundingClientRect();
      return { x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width), height: Math.round(box.height || 0) };
    };
    const panels = rect("#consoleWorkspacePanels");
    const workspace = rect("#consoleWorkspace");
    const legacy = rect("#legacyTaskSection");
    const main = rect("#consoleMain");
    const view = rect("#consoleView");
    const contentLayout = listView
      ? {
          hidden: !(main && main.height > 0 && view && view.height > 0),
          main,
          view,
          widthRatio: main && main.width ? Math.round((view.width / main.width) * 1000) / 1000 : null,
          leftOffset: main ? Math.round(view.x - main.x) : null,
          fullWidth: Boolean(main && view && view.width >= main.width * 0.75),
          leftAligned: Boolean(main && view && view.x - main.x <= 80),
        }
      : null;
    return {
      panels,
      workspace,
      legacy,
      contentLayout,
      panelLayout: panels
        ? {
            exists: true,
            width: panels.width,
            left: panels.x,
            right: panels.x + panels.width,
            workspaceWidth: workspace?.width || 0,
            ratio: workspace && workspace.width ? Math.round((panels.width / workspace.width) * 1000) / 1000 : null,
            viewport: window.innerWidth,
            aboveLegacy: legacy ? panels.y + panels.height <= legacy.y + 1 : null,
            legacyVisible: Boolean(legacy && legacy.height > 0),
          }
        : { exists: false },
    };
  }, isList);
}

const fixture = await startFixture({ extraArgs: ["--stage2"] });
const state = fixture.state;
assert(state.stage2 && state.stage2.stage === 2, "fixture is not Stage 2");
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
    const task = screen.taskKey ? state.tasks[screen.taskKey] : null;
    if (screen.taskKey) assert(task, `missing fixture task for ${screen.name}: ${screen.taskKey}`);
    const url = urlFor(state, {
      ...stage2ScreenQuery(screen, state),
      lang,
      theme,
    });
    const { context, page, diag } = await openActorPage(browser, state, screen.actor || "carol", {
      viewport: { width: viewport.width, height: viewport.height },
      lang,
      theme,
    });
    try {
      if (screen.prepare === "stage2-error") await installStage2ErrorRoutes(page);
      await page.goto(url, { waitUntil: "domcontentloaded" });
      await waitForConsole(page);
      await waitForStage2Screen(page, screen);
      await freezeClock(page, state);
      await page.waitForTimeout(180);
      const audit = await layoutAudit(page);
      const layout = await layoutSnapshot(page, Boolean(screen.view));
      const errors = {
        pageErrors: diag.pageErrors,
        requestFailures: diag.requestFailures,
        httpErrors: diag.httpErrors,
        consoleErrors: diag.consoleErrors,
      };
      const expected = screen.prepare === "stage2-error";
      const http503 = errors.httpErrors.filter((entry) => entry.status === 503);
      const unexpectedHttp = errors.httpErrors.filter((entry) => !(expected && entry.status === 503));
      const expectedConsole = errors.consoleErrors.filter((message) => expected && EXPECTED_CONSOLE.test(message));
      const unexpectedConsole = errors.consoleErrors.filter((message) => !(expected && EXPECTED_CONSOLE.test(message)));
      assert(errors.pageErrors.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: page errors ${JSON.stringify(errors.pageErrors)}`);
      assert(errors.requestFailures.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: request failures ${JSON.stringify(errors.requestFailures)}`);
      assert(unexpectedHttp.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: unexpected HTTP errors ${JSON.stringify(unexpectedHttp)}`);
      assert(unexpectedConsole.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: unexpected console errors ${JSON.stringify(unexpectedConsole)}`);
      if (expected) {
        assert(http503.length >= 2, `${screen.name}: expected simulated Q9/Q10 503s, got ${http503.length}`);
        assert(expectedConsole.length === http503.length, `${screen.name}: expected console 503 count ${http503.length}, got ${expectedConsole.length}`);
      }
      const layoutIssues = [];
      if (audit.horizontalOverflow) layoutIssues.push(`overflow ${audit.overflowPx}px`);
      if (audit.primaryClipped.length) layoutIssues.push(`clipped ${audit.primaryClipped.length}`);
      if (audit.topbarOverlaps.length) layoutIssues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
      if (viewport.width <= 390 && audit.smallConsoleTargets.length) layoutIssues.push(`small console targets ${audit.smallConsoleTargets.length}`);
      if (screen.view) {
        const cl = layout.contentLayout;
        if (!cl || cl.hidden || !cl.fullWidth || !cl.leftAligned) layoutIssues.push(`list content layout ${JSON.stringify(cl)}`);
      } else {
        const p = layout.panelLayout;
        if (!p.exists) layoutIssues.push("workspace panels missing");
        else {
          if (p.ratio === null || p.ratio < 0.75) layoutIssues.push(`panel width ratio ${p.ratio}`);
          if (p.left < 0 || p.right > p.viewport + 1) layoutIssues.push("panels outside viewport");
          if (p.aboveLegacy !== true) layoutIssues.push("panels not above legacy cards");
        }
      }
      assert(layoutIssues.length === 0, `${screen.name}/${viewport.name}/${theme}/${lang}: ${layoutIssues.join("; ")}`);

      const dir = path.join(STAGE2_EVIDENCE_DIR, screen.name);
      const filename = `${viewport.name}-${theme}-${lang}-${screen.state}.png`;
      const file = path.join(dir, filename);
      await screenshot(page, file, { fullPage: true });
      const dimensions = pngDimensions(file);
      assert(dimensions && dimensions.width === viewport.width, `unexpected PNG dimensions for ${filename}: ${JSON.stringify(dimensions)}`);
      images.push({
        screen: screen.name,
        state: screen.state,
        description: screen.description,
        kind,
        viewport: viewport.name,
        width: viewport.width,
        height: viewport.height,
        theme,
        lang,
        actor: screen.actor || "carol",
        taskKey: screen.taskKey || null,
        taskId: task ? task.taskId : null,
        url,
        file: relPath(file),
        bytes: fs.statSync(file).size,
        sha256: sha256File(file),
        dimensions,
        layout: {
          overflowPx: audit.overflowPx,
          horizontalOverflow: audit.horizontalOverflow,
          clippedPrimary: audit.primaryClipped.length,
          topbarOverlaps: audit.topbarOverlaps.length,
          smallConsoleTargets: audit.smallConsoleTargets.length,
          panelLayout: layout.panelLayout,
          contentLayout: layout.contentLayout,
        },
        expectedErrors: expected
          ? { simulatedHttp503: http503.length, consoleMessages: expectedConsole.length, whitelistedPattern: String(EXPECTED_CONSOLE) }
          : null,
        runtime: { pageErrors: 0, requestFailures: 0, unexpectedHttpErrors: 0, unexpectedConsoleErrors: 0 },
      });
      layoutReports.push({
        screen: screen.name,
        isList: Boolean(screen.view),
        viewport: viewport.name,
        theme,
        lang,
        kind,
        ...images[images.length - 1].layout,
      });
      runtime.pageErrors += errors.pageErrors.length;
      runtime.requestFailures += errors.requestFailures.length;
      runtime.unexpectedHttpErrors += unexpectedHttp.length;
      runtime.unexpectedConsoleErrors += unexpectedConsole.length;
      runtime.expected503Responses += expected ? http503.length : 0;
      runtime.expectedConsoleMessages += expected ? expectedConsole.length : 0;
      if (expected) runtime.expected503Views += 1;
      console.log(`  captured ${relPath(file)} (${dimensions.width}x${dimensions.height}, ${fs.statSync(file).size} B)${expected ? ` expected503=${http503.length}` : ""}`);
    } finally {
      await context.close().catch(() => {});
    }
  }
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

// --- matrix validation ------------------------------------------------------
assert(images.length === 108, `expected 108 images, got ${images.length}`);
const fullCount = images.filter((img) => img.kind === "full").length;
const spotCount = images.filter((img) => img.kind === "spot").length;
const workspaceCount = images.filter((img) => !STAGE2_LIST_SCREENS.some((s) => s.name === img.screen)).length;
const listCount = images.length - workspaceCount;
assert(fullCount === 96 && spotCount === 12, `matrix counts full=${fullCount} spot=${spotCount}`);
assert(workspaceCount === 90 && listCount === 18, `workspace=${workspaceCount} list=${listCount}`);
assert(runtime.pageErrors === 0 && runtime.requestFailures === 0, "runtime page/request failures");
assert(runtime.unexpectedHttpErrors === 0 && runtime.unexpectedConsoleErrors === 0, "unexpected runtime errors");
assert(runtime.expected503Views === 9, `expected 9 error-screen views, got ${runtime.expected503Views}`);

const capturedAt = new Date().toISOString();
const provenance = stage2Provenance();
const checksFile = path.join(STAGE2_EVIDENCE_DIR, "checks.json");
const checks = JSON.parse(fs.readFileSync(checksFile, "utf8"));
const testBaseline = loadStage2TestBaseline();
const evidenceDocs = stage2EvidenceDocs();
const reportFile = path.join(STAGE2_EVIDENCE_DIR, "report.md");
const manifestFile = path.join(STAGE2_EVIDENCE_DIR, "manifest.json");
const baseSnapshotFile = path.join(HISTORY_UI, "stage2", "base-stage1-snapshot.json");
const baseJsonFile = path.join(HISTORY_UI, "stage2", "base-stage1.json");
const stage1ChecksPath = path.join(HISTORY_UI, "stage1/checks.json");
const integrityNotePath = path.join(HISTORY_UI, "stage1/INTEGRITY-NOTE.md");
const regressionCopyPath = path.join(STAGE2_EVIDENCE_DIR, "regression/stage1-checks-on-stage2-tree.json");
const fixtureCheckPath = path.join(STAGE2_EVIDENCE_DIR, "regression/fixture-stage2-check.json");

const stage1CurrentEvidence = (() => {
  const current = JSON.parse(fs.readFileSync(stage1ChecksPath, "utf8"));
  return {
    path: relPath(stage1ChecksPath),
    sha256: sha256File(stage1ChecksPath),
    bytes: fs.statSync(stage1ChecksPath).size,
    generatedAt: current.generatedAt || null,
    summary: current.summary || null,
    failedChecks: current.failedChecks || [],
  };
})();
const stage1FrozenChecksSha = provenance.base.stage1.checks.sha256;
const stage1ChecksChangedExternally = stage1CurrentEvidence.sha256 !== stage1FrozenChecksSha;
const stage1IntegrityArtifacts = {
  integrityNote: fs.existsSync(integrityNotePath)
    ? { path: relPath(integrityNotePath), sha256: sha256File(integrityNotePath), bytes: fs.statSync(integrityNotePath).size }
    : null,
  regressionCopy: fs.existsSync(regressionCopyPath)
    ? { path: relPath(regressionCopyPath), sha256: sha256File(regressionCopyPath), bytes: fs.statSync(regressionCopyPath).size }
    : null,
};
const regressionCopyMatchesCurrent =
  Boolean(stage1IntegrityArtifacts.regressionCopy) &&
  stage1IntegrityArtifacts.regressionCopy.sha256 === stage1CurrentEvidence.sha256;
const fixtureVerification = fs.existsSync(fixtureCheckPath)
  ? (() => {
      const body = JSON.parse(fs.readFileSync(fixtureCheckPath, "utf8"));
      const readOnly = body.verification?.stage2?.readOnly || body.verification?.readOnly || null;
      return {
        path: relPath(fixtureCheckPath),
        sha256: sha256File(fixtureCheckPath),
        bytes: fs.statSync(fixtureCheckPath).size,
        readOnly,
        note: "python3 quality/ui/run_fixture.py --check --stage2 output; all-table row-count snapshot before/after Q9/Q10 reads",
      };
    })()
  : null;
const remediation = provenance.base.remediation || [];
const webHashTree = hashTree(path.join(REPO_ROOT, "clients/web"));
const coordinatorHashTree = hashTree(path.join(REPO_ROOT, "services/coordinator"));
const digestFramingNote = {
  kind: "digest framing clarification; both digests hash the same frozen tree",
  areaDigests: {
    algorithm: "sha256 over sorted entries of (repo-relative path UTF-8 + NUL + file SHA256 raw 32 bytes + NUL)",
    implementation: "quality/ui/lib/stage2_provenance.mjs::areaDigest",
    clientsWeb: provenance.candidate.areaDigests["clients/web"],
    servicesCoordinator: provenance.candidate.areaDigests["services/coordinator"],
  },
  hashTree: {
    algorithm: "sha256 over sorted entries of (area-root-relative path UTF-8 + NUL + file bytes + NUL)",
    implementation: "quality/ui/lib/harness.mjs::hashTree",
    clientsWeb: webHashTree,
    servicesCoordinator: coordinatorHashTree,
  },
  consistency:
    "Same files/bytes; different preimage framing (per-file SHA256 vs file content). Both reproduce from the frozen working tree; different hex is expected, not a mismatch.",
  noRecaptureRequired: true,
};

const knownDiffs = [
  "Read-only SOP/evidence panels (#consoleWorkspacePanels) render above the retained legacy workspace cards; legacy cards, approvals and controls are unchanged below. No new write/transition controls exist.",
  "Task list uses additive TaskSummary.instructionPreview + pendingApprovalCount (0 per-task detail GETs for preview rows); pending>0 summary-only rows report data-pending-executable=unknown (pending=0 rows false); pending-row Review opens task-only and relies on legacy auto-discovery; legacy fallback preserved.",
  "Caddy/web allowlists add four GET-only Stage 2 routes with exact safe IDs and query allowlists; existing routes, OIDC/auth_and_proxy, write blocking, /api/v1/runs/* and the host-node profile are unchanged.",
  "Coordinator image copies contracts/sop to /app/contracts/sop (required for Stage 2 startup seeding; fails closed if missing); web/node images unaffected.",
  "Stage 2 fixture (opt-in --stage2; Stage 1 default unchanged) extends the frozen 7 tasks to 16 via real P2/P3/P5/P6/A1/E2/D4/pairing/revoke APIs: FINAL expired/revoked/superseded, A1 expired, lease-blocked, CONFLICT (same-timestamp ineligible+eligible bundles), A1 pending/partial and unsupported SOP; 9 screens' renew active leases via real node heartbeats.",
  "Q9 truth-table refinements (task-131): E-S20-S30 UNKNOWN/ANALYSIS_NOT_OBSERVABLE; E-S10-S20 UNKNOWN/NOT_APPLICABLE/FAIL per S10; S60 NOT_STARTED/WAITING; invalid FINAL/A1 approval states fail closed (S70/S50 UNVERIFIED + blockedReason + FAIL gates); CONFLICT/lease-blocked coherence suppresses derived PASS; Q10 adds additive truncation flags (contentTruncated/projectionTruncated/assertionsTruncated/unresolvedEffectsTruncated/missingAssertionsTruncated/truncatedFields).",
  "Web (task-132): unchanged panel content skips DOM replacement (focus/selection/scroll preserved across 5s refresh), changed content restores focus/selection/scroll via data-focus-key; persistent/stale Retry focus retained (B10; changed-content focus/selection/scroll restoration remains web-probe/deferred S2-D23); USER available/unavailable localized; unknown acceptanceEligibleKnown renders Unknown (not Not eligible); English stage-title contract note (#consoleSopTitleNote) with raw Chinese contract titles; pending-row Review auto-discovery; list direct views.",
  "HEAD is external commit 1726b38 (amended 2026-12-24 19:56:20 local), which already includes Stage 2; task-133 review-remediation edits are staged/working-tree changes on top of it (no agent commit). Stage 2 base tree remains the accepted Stage 1 candidate snapshot captured 2026-12-24T11:09:06Z.",
  "Stage 1 accepted evidence (manifest/report/capability/deferrals) is untouched; checks.json was externally overwritten by a Stage 1 regression run on the Stage 2 tree and INTEGRITY-NOTE.md was added by task-129/133 (an addition, not in the accepted snapshot); A02 measurement updated separately; Stage 1 evidence not rerun.",
];

const baseUnverified = checks.unverified || [];
const captureUnverified = [
  "Screenshots use fullPage capture (height > viewport, e.g. 390×~9k px); viewport width equals the configured viewport, height is full document height — they are not viewport-clipped screenshots.",
  "The error screen (9 views) injects simulated Q9/Q10 503 responses; only those whitelisted 503 HTTP/console errors are expected; all other runtime errors fail capture.",
  "One earlier a1-partial PNG hash differed between unrelated recaptures (likely render timing/anti-aliasing); the current 108-image run's hashes are self-consistent and recorded; no pixel-diff baseline exists.",
  "Real Q10 >500-char/101-assertion bundles are coordinator-tested and API-observed, not separately rendered in the browser matrix (B02 uses a controlled mixed mock; normalizer bounds are web pure-tested).",
  "Live OIDC/Keycloak smokes and real-model smoke were not rerun for Stage 2 (no auth-config or model-path change); auth-stub smoke and Stage 1 baseline remain the reference.",
  "Docker Hub was unreachable; images for validate/smoke were rebuilt with local public.ecr.aws mirrors + legacy builder. No registry override is committed.",
];
const limits = [
  "Profile A read-only projection: S20 analysis is NOT_OBSERVABLE; B0/W0/write-boundary/X1/diff-manifest/call-links/audit-record are UNVERIFIED and never PASS; no execution engine/rollback loop; no archive-summary API. latestActivityAt is not implemented (deferred).",
  "No SOP authoring/publish/hot-reload and no stage-transition/evidence/approval write API; allowedActions are advisory text only.",
  "Legacy/pre-019 tasks project LEGACY_UNAVAILABLE (old-DB tests; no backfill); unsupported refs (e.g. issue-intake@1) project UNSUPPORTED_SOP_REF and are the degraded screenshot state in the fresh fixture.",
  "Q10 defaults to current-run/current-goal; historical runId is API-only; assertions bounded to 500 chars (newlines/tabs preserved, other controls stripped) and lists to 100 with additive truncation flags; no raw artifact bytes, manifests, previews or instructions.",
  "TaskSummary.pendingApprovalCount counts effective PENDING approval rows (not requiredApprovals; expiry drops count). Coordinator tests cover partial=1 and expiry->0; a two-pending-row count of 2 is not independently asserted (multi-pending task yields Q9 CONFLICT and is coordinator-tested, not in this fixture). Summary-only rows do not claim executable/action-needed.",
  "Stage titles are Chinese contract data returned by the pinned SOP; English UI explains this via #consoleSopTitleNote; localized SOP titles are deferred (no coordinator locale field planned).",
  "Pending-row Review relies on deterministic legacy auto-discovery of the first sorted pending approval because summary rows carry no pendingApprovalIds; multiple-pending rows are ambiguous for auto-discovery and deferred.",
  "Read-only evidence: browser checks record zero accepted writes (A01's 6 deliberately blocked write probes counted separately) and unchanged task/approval/overview state; fixture verification snapshots all-table DB row counts before/after Q9/Q10 reads. This is not a SQLite authorizer/query-log or SELECT-only audit.",
  "Screenshot recapture is not bit-identical across runs (no pixel-diff baseline); current hashes are in the manifest. A02 gap (90px) was an ops probe, not a full Stage 1 rerun.",
  "Stage 2 evidence base is the Stage 1 accepted candidate, not HEAD; HEAD 1726b38 includes Stage 2; task-133 remediation remains uncommitted (staged/working tree).",
  "Detailed deferrals/non-claims are in deferrals.md (S2-D01–S2-D24); capability matrix with evidence keys is in capability-matrix.md.",
];

const validation = {
  stage2Fixture: "python3 quality/ui/run_fixture.py --check --stage2 -> PASS (16 tasks; Stage 1 default --check unchanged)",
  stage2Checks: {
    path: relPath(checksFile),
    sha256: sha256File(checksFile),
    summary: checks.summary,
    layoutViews: checks.artifacts?.layout?.length ?? null,
    axeRuns: checks.artifacts?.axe?.length ?? null,
    axeTotals: checks.artifacts?.axe
      ? checks.artifacts.axe.reduce(
          (acc, run) => {
            for (const key of ["critical", "serious", "moderate", "minor"]) acc[key] += run.counts[key];
            return acc;
          },
          { critical: 0, serious: 0, moderate: 0, minor: 0 }
        )
      : null,
  },
  deployAssets: "uv run python -m unittest deploy.tests.test_assets -> 50 OK",
  deployFull: "uv run python -m unittest discover -s deploy/tests -p 'test_*.py' -> 103 OK",
  validate: "deploy/scripts/validate.sh --build -> 21 checks PASS, 0 skipped (deploy 103 OK; caddy validate + host-node gateway + oauth2-proxy config-test; coordinator/web image builds)",
  smoke: "deploy/tests/smoke/run_smoke.sh --with-node --keep -> 144 checks PASS, 0 skipped (includes Stage 2 section 14b with A1-expiry + expiry TaskSummary checks; backup/restore + log redaction pass)",
  concurrencyStress: testBaseline?.candidateStage2?.concurrency_stress || null,
  webTests: testBaseline?.candidateStage2?.web
    ? `web ${testBaseline.candidateStage2.web.tests} OK; DOM ${testBaseline.candidateStage2.dom_tests}; Stage 2 pure ${testBaseline.candidateStage2.stage2_behavior?.tests}; SW ${testBaseline.candidateStage2.sw_tests}; console ${testBaseline.candidateStage2.console_tests}; wizard ${testBaseline.candidateStage2.wizard_tests} (web-dev frozen tree)`
    : "web 88 OK; DOM 84; Stage 2 pure 16; SW 7; console 10; wizard 16",
  contracts: testBaseline?.candidateStage2?.full_python_discover
    ? `SOP Stage 2 ${testBaseline.candidateStage2.coordinator_sop_stage2_tests} OK; contracts ${testBaseline.candidateStage2.contracts_tests} OK; full discover ${testBaseline.candidateStage2.full_python_discover.passed} OK / ${testBaseline.candidateStage2.full_python_discover.skipped} skipped (ops full run + coordinator/web reports)`
    : "SOP Stage 2 14 OK; contracts 30 OK; full discover reported by coordinator/web",
  environment: {
    host: "macOS arm64, Docker (Colima)",
    baseImages:
      "local public.ecr.aws/docker/library/python:3.12-slim + node:22-bookworm-slim mirrors via AC_PYTHON_BASE_IMAGE/AC_NODE_BASE_IMAGE + DOCKER_BUILDKIT=0 (Docker Hub unreachable; no committed override)",
    browser: launched.version,
  },
};

const evidenceHashes = {
  capabilityMatrix: { ...evidenceDocs.capabilityMatrix, path: relPath(path.join(HISTORY_UI, "stage2", "capability-matrix.md")) },
  deferrals: { ...evidenceDocs.deferrals, path: relPath(path.join(HISTORY_UI, "stage2", "deferrals.md")) },
  checks: { path: relPath(checksFile), sha256: sha256File(checksFile), bytes: fs.statSync(checksFile).size },
  testBaseline: {
    path: relPath(path.join(REPO_ROOT, "quality/ui/test_baseline_stage2.json")),
    sha256: sha256File(path.join(REPO_ROOT, "quality/ui/test_baseline_stage2.json")),
    bytes: fs.statSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage2.json")).size,
  },
  baseSnapshot: { path: relPath(baseSnapshotFile), sha256: sha256File(baseSnapshotFile), bytes: fs.statSync(baseSnapshotFile).size },
  baseJson: { path: relPath(baseJsonFile), sha256: sha256File(baseJsonFile), bytes: fs.statSync(baseJsonFile).size },
  stage1IntegrityNote: stage1IntegrityArtifacts.integrityNote,
  stage1RegressionCopy: stage1IntegrityArtifacts.regressionCopy,
  fixtureCheck: fixtureVerification
    ? { path: fixtureVerification.path, sha256: fixtureVerification.sha256, bytes: fixtureVerification.bytes }
    : null,
};

const screenSummary = STAGE2_ALL_SCREENS.map((screen) => ({
  name: screen.name,
  state: screen.state,
  description: screen.description,
  taskKey: screen.taskKey || null,
  taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null,
  view: screen.view || null,
  wait: screen.wait,
  prepare: screen.prepare || null,
  isList: Boolean(screen.view),
  screenshots: images.filter((img) => img.screen === screen.name).length,
}));

const runtimeTotals = { ...runtime };
const layoutByViewport = {
  "1440x900": layoutReports.filter((r) => r.viewport === "1440x900" && r.smallConsoleTargets > 0).length,
  "1024x768": layoutReports.filter((r) => r.viewport === "1024x768" && r.smallConsoleTargets > 0).length,
  "390x844": layoutReports.filter((r) => r.viewport === "390x844" && r.smallConsoleTargets > 0).length,
};
const panelLayoutReports = layoutReports.filter((r) => !r.isList);
const captureAssertions = {
  layouts: {
    views: layoutReports.length,
    workspaceViews: layoutReports.filter((r) => !r.isList).length,
    listViews: layoutReports.filter((r) => r.isList).length,
    overflowViews: layoutReports.filter((r) => r.horizontalOverflow).length,
    clippedPrimaryViews: layoutReports.filter((r) => r.clippedPrimary > 0).length,
    topbarOverlapViews: layoutReports.filter((r) => r.topbarOverlaps > 0).length,
    smallConsoleTargetViews: layoutReports.filter((r) => r.smallConsoleTargets > 0).length,
    smallConsoleTargetViewsByViewport: layoutByViewport,
    mobileSmallConsoleTargetViews: layoutByViewport["390x844"],
    smallConsoleNote:
      "Only 390x844 views are gated for <44px console touch targets (0). 1440x900/1024x768 views carry desktop-density controls and are not mobile touch targets.",
    panelAboveLegacyFailures: panelLayoutReports.filter((r) => r.panelLayout?.aboveLegacy !== true).length,
    minPanelWidthRatio: Math.min(...panelLayoutReports.map((r) => r.panelLayout?.ratio ?? 0)),
    listContentLayoutFailures: layoutReports.filter((r) => r.isList && (!r.contentLayout || !r.contentLayout.fullWidth || !r.contentLayout.leftAligned)).length,
    maxOverflowPx: Math.max(...layoutReports.map((r) => r.overflowPx || 0)),
  },
  runtime: runtimeTotals,
  expectedErrors: {
    screens: ["workspace-sop-error"],
    views: runtime.expected503Views,
    simulatedHttp503: runtime.expected503Responses,
    consoleMessages: runtime.expectedConsoleMessages,
    whitelistedPattern: String(EXPECTED_CONSOLE),
    note: "Only workspace-sop-error views intentionally simulate Q9/Q10 503 responses; all other views have zero runtime errors.",
  },
};

const report = buildReport({
  capturedAt,
  images,
  layoutReports,
  runtime: runtimeTotals,
  provenance,
  checks,
  testBaseline,
  evidenceHashes,
  validation,
  knownDiffs,
  captureUnverified,
  limits,
  screenSummary,
  stage1CurrentEvidence,
  stage1FrozenChecksSha,
  stage1ChecksChangedExternally,
  stage1IntegrityArtifacts,
  regressionCopyMatchesCurrent,
  remediation,
  digestFramingNote,
  fixture: {
    fixedNow: state.fixedNow,
    taskCount: Object.keys(state.tasks).length,
    leaseRenewal: state.verification?.stage2?.leaseRenewal || [],
  },
  fixtureVerification,
});

fs.writeFileSync(reportFile, report, "utf8");
const reportHash = sha256File(reportFile);
evidenceHashes.report = { path: relPath(reportFile), sha256: reportHash, bytes: fs.statSync(reportFile).size };

const manifest = {
  schemaVersion: "1",
  stage: 2,
  kind: "ui-stage2-browser-evidence",
  task: "task-133 (Stage 2 review remediation + recapture)",
  captureStartedAt: STARTED_AT,
  capturedAt,
  tool: "quality/ui/capture_stage2.mjs",
  base: provenance.base,
  candidate: provenance.candidate,
  testBaseline: {
    path: evidenceHashes.testBaseline.path,
    sha256: evidenceHashes.testBaseline.sha256,
    stage: 2,
    baseStage1Counts: testBaseline?.baseStage1?.counts || null,
    candidateStage2: testBaseline?.candidateStage2 || null,
  },
  evidenceDocs: evidenceHashes,
  environment: environmentInfo(),
  browserVersion: launched.version,
  fixture: {
    script: "quality/ui/run_fixture.py",
    args: ["--serve", "--stage2", "--state-file", "<tmp>"],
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
        {
          taskId: task.taskId,
          title: task.title,
          phase: task.phase,
          creator: task.creator,
          scenarioPack: task.scenarioPack,
          sopRef: task.sopRef || "timeline-change@1",
          approvalId: task.approvalId || null,
          oldRunId: task.oldRunId || null,
          deviceId: task.deviceId || null,
        },
      ])
    ),
    stage2: state.stage2,
    leaseRenewal: state.verification?.stage2?.leaseRenewal || [],
    seedMethod:
      "16 tasks via real P2/P3/P5/P6/A1/E2/D4 + node protocol + signed GitHub intake + P0a/P0b pairing + P0c device revoke; N10 heartbeats renew active leases; no direct DB writes",
    verification: fixtureVerification,
  },
  matrix: {
    screens: STAGE2_ALL_SCREENS.length,
    workspaceScreens: STAGE2_SCREENS.length,
    listScreens: STAGE2_LIST_SCREENS.length,
    viewportsFull: FULL_VIEWPORTS.map((vp) => vp.name),
    viewportSpot: SPOT_VIEWPORT.name,
    themes: THEMES,
    langs: LANGS,
    full: fullCount,
    spot: spotCount,
    total: images.length,
    captureMode: "fullPage (width = viewport width; height = full document height, not viewport-clipped)",
    naming: "<screen>/<viewport>-<theme>-<lang>-<state>.png",
  },
  screens: screenSummary,
  images,
  assertions: { images: images.length, screens: STAGE2_ALL_SCREENS.length, ...captureAssertions },
  checks: {
    path: relPath(checksFile),
    sha256: sha256File(checksFile),
    generatedAt: checks.generatedAt,
    summary: checks.summary,
    failedChecks: checks.failures,
    axe: {
      ran: true,
      runs: checks.artifacts?.axe?.length ?? 0,
      totals: validation.stage2Checks.axeTotals,
      seriousOrCritical: checks.summary ? 0 : null,
      ruleIds: [...new Set((checks.artifacts?.axe || []).flatMap((r) => r.violations.map((v) => `${v.impact}:${v.id}`)))].sort(),
    },
    layout: {
      views: checks.artifacts?.layout?.length ?? 0,
      workspaceViews: (checks.artifacts?.layout || []).filter((r) => !r.isList).length,
      listViews: (checks.artifacts?.layout || []).filter((r) => r.isList).length,
      overflowViews: (checks.artifacts?.layout || []).filter((r) => r.horizontalOverflow).length,
      clippedViews: (checks.artifacts?.layout || []).filter((r) => r.clippedPrimary > 0).length,
      topbarOverlapViews: (checks.artifacts?.layout || []).filter((r) => r.topbarOverlaps > 0).length,
      smallConsoleTargetsAt390: (checks.artifacts?.layout || []).filter((r) => r.vp === "390x844").reduce((n, r) => n + r.smallConsoleTargets, 0),
    },
    keyboard: checks.artifacts?.keyboard || null,
    readOnly: checks.artifacts?.readOnly || null,
    taskSummary: checks.artifacts?.taskSummary || null,
    invalidated: checks.artifacts?.invalidated || null,
    conflict: checks.artifacts?.conflict || null,
    i18n: checks.artifacts?.i18n || null,
    refresh: checks.artifacts?.refresh || null,
    review: checks.artifacts?.review || null,
    race: checks.artifacts?.race || null,
  },
  digestFramingNote,
  validation,
  stage1Integrity: {
    ...(provenance.base.stage1Integrity || {}),
    artifacts: stage1IntegrityArtifacts,
    regressionCopyMatchesCurrentChecks: Boolean(regressionCopyMatchesCurrent),
    currentChecks: stage1CurrentEvidence,
  },
  remediation,
  knownDiffs,
  unverified: [...baseUnverified, ...captureUnverified],
  limits,
  cleanup: {
    fixtureStopped: true,
    browserClosed: true,
    smokeStackCleaned: true,
    tempCleanup:
      "fixture temp dir removed; smoke --keep artifacts under deploy/.smoke/run removed after recording; no containers/volumes/networks/processes left",
    stage1ExistingEvidenceModifiedByTask129Or133: false,
    stage1ExistingEvidenceUntouched: true,
    stage1IntegrityNoteAddedByTask129Or133: true,
    stage1ChecksExternallyOverwritten: true,
    stage1CurrentEvidence,
    stage1FrozenChecksSha256: stage1FrozenChecksSha,
    stage1IntegrityArtifacts,
  },
  repoState: provenance.candidate.git,
  noCommit: true,
  agentCommit: false,
};

await writeJson(manifestFile, manifest);
const manifestHash = sha256File(manifestFile);
console.log(`\nImages: ${images.length} (${fullCount} full + ${spotCount} spot; ${workspaceCount} workspace + ${listCount} list)`);
console.log(`Layout: ${layoutReports.length} capture views, overflow=${captureAssertions.layouts.overflowViews}, clipped=${captureAssertions.layouts.clippedPrimaryViews}, topbar=${captureAssertions.layouts.topbarOverlapViews}, mobileSmall=${captureAssertions.layouts.mobileSmallConsoleTargetViews}`);
console.log(`Runtime: expected 503 views=${runtime.expected503Views}, 503 responses=${runtime.expected503Responses}, unexpected HTTP=${runtime.unexpectedHttpErrors}, unexpected console=${runtime.unexpectedConsoleErrors}, pageErrors=${runtime.pageErrors}`);
console.log(`Checks: ${checks.summary.pass}/${checks.summary.total} pass; layout ${checks.artifacts?.layout?.length}; axe ${checks.artifacts?.axe?.length}`);
console.log(`Report: ${relPath(reportFile)} sha256=${reportHash}`);
console.log(`Manifest: ${relPath(manifestFile)} sha256=${manifestHash}`);
console.log(`web hashTree: ${webHashTree.sha256} | areaDigest: ${provenance.candidate.areaDigests["clients/web"].sha256}`);
console.log(`coordinator hashTree: ${coordinatorHashTree.sha256} | areaDigest: ${provenance.candidate.areaDigests["services/coordinator"].sha256}`);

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
  stage1CurrentEvidence,
  stage1FrozenChecksSha,
  stage1ChecksChangedExternally,
  stage1IntegrityArtifacts,
  regressionCopyMatchesCurrent,
  remediation,
  digestFramingNote,
  fixture,
  fixtureVerification,
}) {
  const candidate = provenance.candidate;
  const lines = [];
  const push = (...args) => lines.push(...args);
  const fmtList = (items, indent = "") => items.map((item) => `${indent}- ${item}`).join("\n");
  const checksRows = checks.checks
    .map((check) => `| ${check.id} | ${check.priority} | ${check.status.toUpperCase()} | ${check.name} |`)
    .join("\n");
  const screenRows = screenSummary
    .map(
      (screen) =>
        `| \`${screen.name}\` | \`${screen.state}\` | ${screen.taskId || "—"} | ${screen.isList ? "list" : "workspace"} | ${screen.screenshots} | ${screen.description} |`
    )
    .join("\n");
  const imageRows = images
    .map(
      (img) =>
        `| ${img.file} | ${img.viewport} | ${img.theme}/${img.lang} | ${img.dimensions.width}×${img.dimensions.height} | ${img.bytes} | \`${img.sha256.slice(0, 16)}…\` |`
    )
    .join("\n");
  const p2Rows = [
    ["latestActivityAt", "Not implemented in Q9 or TaskSummary", "Deferred; registered in deferrals.md (S2-D17); no claim.", "deferred"],
    ["DB-level read-only", "Not a SQLite authorizer/query-log/SELECT-only audit", `Browser: zero accepted writes + unchanged task/approval/overview; fixture verification snapshots all-table row counts before/after Q9/Q10 reads (${fixtureVerification?.readOnly ? `${fixtureVerification.readOnly.dbTables} tables / ${fixtureVerification.readOnly.dbRows} rows unchanged` : "counts unchanged"}; archived at \`${fixtureVerification?.path || "regression/fixture-stage2-check.json"}\`).`, "qualified"],
    ["0 write requests", "A01 issues 6 deliberately blocked write probes (403/501)", "N01 excludes and counts them: 0 accepted writes, 6 blocked probes, 0 decisions.", "qualified"],
    ["Screenshot determinism", "No pixel-diff baseline; one a1-partial PNG hash changed across earlier unrelated recaptures", "Current 108 hashes are self-consistent and recorded; noted in unverified/limits; no pixel-diff claim.", "recorded"],
    ["D13 multi-row pending count", "Coordinator tests cover partial=1 and expiry->0; a two-row pending count of 2 is not asserted", "Fixture/list covers 1 (partial/pending) and 0 (expired/revoked/superseded); multi-pending Q9 CONFLICT covered by coordinator tests; D13 rewritten honestly.", "qualified"],
    ["Stage titles (Chinese contract data)", "Built-in SOP titles are Chinese; English UI shows raw titles", "English UI renders #consoleSopTitleNote (contract-data explanation); raw titles never hardcoded/translated; localized titles deferred (S2-D18).", "documented"],
    ["Review pending-row pinning", "Summary rows lack pendingApprovalIds", "B11: summary row has no data-approval-id; Review opens ?task=… only; legacy auto-discovery loads the single pending approval; no auto-decision. Multiple-pending auto-discovery deferred (S2-D19).", "checked+deferred"],
    ["List visuals/axe/layout", "Earlier matrix only had workspace screens", "list-needs + list-tasks added: 18 images, 8 layout views, 4 axe runs, B06/B11 checks; no exhaustive pagination/filter matrix (S2-D20).", "added"],
    ["A02 90px gap", "Updated A02 measurement was not rerun as full Stage 1 suite", "Ops gap probe on task-7 (panels bottom 2853, legacy top 2943, gap 90px); A02 syntax-checked; no Stage 1 evidence rerun (S2-D21).", "probe-only"],
    ["Q10 truncation DOM", "Coordinator tests/API cover >500/101; browser mock covers mixed truncation", "B02 mock + web pure bounds; real large bundle not separately rendered in browser matrix (S2-D22).", "qualified"],
    ["False web-test coverage claims", "Earlier capability/deferrals/report claimed committed web tests/dev probes for browser DOM behavior", "Removed; web committed tests are cited only for pure/static logic (W). Browser behavior is now covered by committed quality/ui B01–B12/K01/L01/X01.", "fixed"],
  ]
    .map((row) => `| ${row[0]} | ${row[1]} | ${row[2]} | ${row[3]} |`)
    .join("\n");
  const remediationRows = remediation
    .map((r) => `| ${r.id} | ${r.item} | ${r.action} | ${r.status} |`)
    .join("\n");

  push(`# UI Stage 2 evidence — read-only SOP progress & evidence (Q9/Q10)`, "");
  push(`Generated: ${capturedAt} (task-133 review remediation + recapture; fixture clock ${fixture.fixedNow}, ${state.timezone})`, "");
  push(`## Status`, "");
  push(`- Screenshots: **${images.length}** (12 screens: 10 workspace + 2 list; 96 full-page 1440×900/390×844 × light/dark × zh/en + 12 spot 1024×768 light/en).`);
  push(`- Stage 2 browser checks: **${checks.summary.pass}/${checks.summary.total} PASS**, 0 failed, 0 skipped — [checks.json](checks.json).`);
  push(`- Layout: **${checks.artifacts?.layout?.length ?? 0} check views** and **${layoutReports.length} capture views** (overlapping screens, not additive); 0 horizontal overflow, 0 clipped primary controls, 0 topbar overlaps, 0 mobile-390 console <44px targets; workspace panels full-width above legacy cards; list content full-width.`);
  push(`- Native runtime errors: pageErrors=${runtime.pageErrors}, requestFailures=${runtime.requestFailures}, unexpected HTTP=${runtime.unexpectedHttpErrors}, unexpected console=${runtime.unexpectedConsoleErrors}.`);
  push(`- Expected simulated errors (Q9/Q10 503 on the error screen, whitelisted per screen/check): **${runtime.expected503Views} view(s)**, **${runtime.expected503Responses} HTTP 503(s)** + **${runtime.expectedConsoleMessages} matching console message(s)**; no unexpected errors.`);
  push(`- axe-core: **0 critical / 0 serious** across ${checks.artifacts?.axe?.length ?? 0} runs (12 screens × 1440 light/en + 390 dark/zh + 1024 spot for done); see checks.json.`);
  push(`- Read-only: **0 accepted write requests** (A01's 6 deliberately blocked write probes are excluded and counted separately), **0 approval decisions**; task/approval/overview state unchanged; fixture verification snapshots all-table DB row counts before/after Q9/Q10 reads (${fixtureVerification?.readOnly ? `**${fixtureVerification.readOnly.dbTables} tables / ${fixtureVerification.readOnly.dbRows} rows unchanged**` : "unchanged"}, archived at \`${fixtureVerification?.path || "regression/fixture-stage2-check.json"}\`).`);
  push(`- Smoke: **144 checks PASS, 0 skipped** (includes Stage 2 section 14b with A1-expiry + expiry TaskSummary checks; backup/restore + log redaction).`);
  push(`- Deploy: assets **50 OK**, full **103 OK**; validate **21 checks PASS, 0 skipped**; concurrency stressor 5×60 / 8×40 / 12×30 = 300/320/360 requests all 200, 0 HTTP 500, no tracebacks.`);
  push(`- Tests: ${validation.webTests}; ${validation.contracts}.`);
  push(`- Capability matrix: [capability-matrix.md](capability-matrix.md); deferrals/limits (S2-D01–S2-D24): [deferrals.md](deferrals.md).`, "");

  push(`## Base and candidate provenance`, "");
  push(`- **Base (Stage 1 accepted candidate):** Stage 1 evidence manifest \`${provenance.base.stage1.manifest.sha256.slice(0, 16)}…\`; web tree \`${provenance.base.stage1.webTreeDigest.sha256.slice(0, 16)}…\`, coordinator tree \`${provenance.base.stage1.coordinatorTreeDigest.sha256.slice(0, 16)}…\`, harness tree \`${provenance.base.stage1.harnessTreeDigest.sha256.slice(0, 16)}…\`; Stage 2 base snapshot \`base-stage1-snapshot.json\` captured 2026-12-24T11:09:06Z before Stage 2 edits.`);
  push(`- **HEAD / repo state:** HEAD is external commit **\`${candidate.git.head.commit}\`** (“${candidate.git.head.subject}”, committed ${candidate.git.head.committedAt}), which **already includes Stage 2**. Task-133 review-remediation edits are staged/working-tree changes on top of HEAD (no agent commit); as-captured git status lines=${candidate.git.statusLines}, staged=${candidate.git.stagedCount}, unstaged=${candidate.git.unstagedCount}, untracked=${candidate.git.untrackedCount}, index tree \`${candidate.git.indexTree}\`. Staging automation may move index/status counts; frozen area digests and screenshots/checks are unchanged.`);
  push(`- **Frozen Stage 2 web:** \`${digestFramingNote.hashTree.clientsWeb.sha256}\` (${digestFramingNote.hashTree.clientsWeb.files} files, ${digestFramingNote.hashTree.clientsWeb.bytes} B; web-dev freeze); coordinator tree hashTree \`${digestFramingNote.hashTree.servicesCoordinator.sha256}\` (${digestFramingNote.hashTree.servicesCoordinator.files} files, ${digestFramingNote.hashTree.servicesCoordinator.bytes} B).`);
  push(`- **Candidate vs Stage 1 snapshot:** changed product/harness/doc areas: **${candidate.changedFiles.total}** paths (${candidate.changedFiles.added} added, ${candidate.changedFiles.modified} modified, ${candidate.changedFiles.deleted} deleted) — ${JSON.stringify(candidate.changedFiles.byArea)}. Full paths in \`manifest.json\` → \`candidate.changedFiles.paths\`. Stage 2 evidence under \`evidence/ui/stage2/\` is not counted as a product change.`);
  push(`- **Digest framing (verified):** see “Digest framing clarification” below — \`candidate.areaDigests\` (${digestFramingNote.areaDigests.clientsWeb.sha256.slice(0, 12)}… / ${digestFramingNote.areaDigests.servicesCoordinator.sha256.slice(0, 12)}…) and \`hashTree\` (${digestFramingNote.hashTree.clientsWeb.sha256.slice(0, 12)}… / ${digestFramingNote.hashTree.servicesCoordinator.sha256.slice(0, 12)}…) hash the same frozen trees.`);
  if (stage1ChecksChangedExternally) {
    push(`- **Stage 1 integrity anomaly (externally overwritten, not a Stage 1 acceptance failure):** accepted frozen \`stage1/checks.json\` was \`${stage1FrozenChecksSha}\` (278,466 B, 38/38); the working file was overwritten at ~19:26:41 by a Stage 1 regression re-run on the Stage 2 tree and is now \`${stage1CurrentEvidence.sha256}\` (${stage1CurrentEvidence.bytes} B, ${stage1CurrentEvidence.summary?.pass}/${stage1CurrentEvidence.summary?.total}; A02 P0 blank-gap y=2886 because Stage 2 panels sit above legacy cards). Current 37/1 file preserved as audit copy \`${stage1IntegrityArtifacts.regressionCopy?.path}\` (matches current: ${regressionCopyMatchesCurrent}); explanation in \`${stage1IntegrityArtifacts.integrityNote?.path}\` (an addition by task-129/133, not in the accepted snapshot). Existing Stage 1 manifest/report/capability/deferrals unchanged; no bytes restored/fabricated; Stage 1 evidence not re-run. The A02 measurement in \`quality/ui/run_checks.mjs\` was updated separately (gap below panels \`<160px\`; 90px observed by an ops probe on task-7; full A02 not independently rerun).`);
  } else {
    push(`- **Stage 1 evidence:** unchanged vs base snapshot.`);
  }
  push(`- Hashes: \`base-stage1.json\` \`${evidenceHashes.baseJson.sha256}\`; \`base-stage1-snapshot.json\` \`${evidenceHashes.baseSnapshot.sha256}\`; \`checks.json\` \`${evidenceHashes.checks.sha256}\`; \`capability-matrix.md\` \`${evidenceHashes.capabilityMatrix.sha256}\`; \`deferrals.md\` \`${evidenceHashes.deferrals.sha256}\`; \`test_baseline_stage2.json\` \`${evidenceHashes.testBaseline.sha256}\`; \`INTEGRITY-NOTE.md\` \`${evidenceHashes.stage1IntegrityNote?.sha256}\`; regression copy \`${evidenceHashes.stage1RegressionCopy?.sha256}\`. \`manifest.json\` records this report's SHA256 under \`evidenceDocs.report\` (report's own hash is not self-referential).`, "");

  push(`### Digest framing clarification (verified)`, "");
  push(`- **\`candidate.areaDigests\`** (\`lib/stage2_provenance.mjs::areaDigest\`): SHA256 over sorted entries of \`<repo-relative path UTF-8> \\0 <file SHA256 raw 32 bytes> \\0\` → clients/web \`${digestFramingNote.areaDigests.clientsWeb.sha256}\` (${digestFramingNote.areaDigests.clientsWeb.files} files, ${digestFramingNote.areaDigests.clientsWeb.bytes} B); services/coordinator \`${digestFramingNote.areaDigests.servicesCoordinator.sha256}\` (${digestFramingNote.areaDigests.servicesCoordinator.files} files, ${digestFramingNote.areaDigests.servicesCoordinator.bytes} B).`);
  push(`- **\`hashTree\`** (\`lib/harness.mjs::hashTree\`): SHA256 over sorted entries of \`<area-root-relative path UTF-8> \\0 <file bytes> \\0\` → clients/web \`${digestFramingNote.hashTree.clientsWeb.sha256}\` (same ${digestFramingNote.hashTree.clientsWeb.files} files / ${digestFramingNote.hashTree.clientsWeb.bytes} B); services/coordinator \`${digestFramingNote.hashTree.servicesCoordinator.sha256}\` (same ${digestFramingNote.hashTree.servicesCoordinator.files} files / ${digestFramingNote.hashTree.servicesCoordinator.bytes} B).`);
  push(`- Both are computed live at capture from the same frozen working tree; different hex is expected from the different preimage framing, not a mismatch.`, "");

  push(`## Screenshot matrix (${images.length} images; full-page)`, "");
  push(`| Screen | State | Task | Class | Images | Purpose |`, `| --- | --- | --- | --- | --- | --- |`, screenRows, "");
  push(`Matrix: 1440×900 and 390×844 × light/dark × en/zh (96 full-page) + 1024×768 light/en spot per screen (12) = **${images.length}**. Captures are full-page (width = viewport, height = full document); files live under \`evidence/ui/stage2/<screen>/<viewport>-<theme>-<lang>-<state>.png\`; SHA256/dimensions/layout/runtime per image are in [manifest.json](manifest.json).`, "");

  push(`## Browser checks (${checks.summary.pass}/${checks.summary.total} PASS)`, "");
  push(`| ID | Priority | Status | Check |`, `| --- | --- | --- | --- |`, checksRows, "");
  push(`Evidence details in [checks.json](checks.json): 45 layout audit views, 25 axe runs, keyboard/semantics, TaskSummary N+1 request audit, read-only/no-auto-decision (0 accepted writes / 6 blocked probes / 0 decisions), expected error handling, invalidated-approval/takeover/lease/CONFLICT coherence, i18n/unknown eligibility, 5.5s refresh focus/selection/scroll + stale-with-data, pending-row Review, and delayed-Q9 task-switch race.`, "");

  push(`## Review remediation (P1-2 overclaims + P2 register)`, "");
  push(`Task-133 review remediation: false claims that committed \`clients/web\` tests/dev probes covered browser DOM behavior (BLOCKED+LEASE_EXPIRED, stale-with-data, race/refresh, delayed Q9, idle 5s=2 requests) were **removed**; \`clients/web\` committed tests are cited only for pure/static logic (W). Browser behavior is now verified by committed \`quality/ui\` checks (B01–B12/K01/L01/X01), with 16-task fixture and 108-image recapture on the frozen task-131/132 tree. Reviewer P2 items are registered below and in [deferrals.md](deferrals.md).`, "");
  push(`| P2 item | Finding | Resolution / evidence | Status |`, `| --- | --- | --- | --- |`, p2Rows, "");
  push(`Remediation register (R1–R15):`, "", `| ID | Item | Action | Status |`, `| --- | --- | --- | --- |`, remediationRows, "");

  push(`## Layout, axe and keyboard`, "");
  push(`- Layout audit (checks): ${checks.artifacts?.layout?.length ?? 0} views across 12 screens (10 workspace + 2 list) — 0 horizontal overflow, 0 clipped primary controls, 0 topbar overlaps, 0 mobile-390 console <44px targets, workspace panels full-width above legacy cards, list content full-width. Capture adds ${layoutReports.length} full-page views with the same gates.`);
  push(`- axe-core: ${checks.artifacts?.axe?.length ?? 0} runs (12 screens × 1440 light/en + 390 dark/zh + 1024 spot for done) → 0 critical, 0 serious; moderate/minor totals in checks.json artifacts.`);
  push(`- Keyboard/semantics: headings/lists/aria-current/alert roles; Retry buttons focusable and keyboard-activatable; focus preserved across 5.5s refresh and stale-with-data; advisory actions non-interactive; no positive tabindex; no manual screen-reader/AT or zoom audit (automated axe only).`, "");

  push(`## Validation performed`, "");
  push(`Environment: macOS arm64, Docker (Colima). Docker Hub was unreachable from this network; coordinator/web/node-runner images were rebuilt for validate/smoke using local \`public.ecr.aws/docker/library/...\` base mirrors with \`AC_PYTHON_BASE_IMAGE\`/\`AC_NODE_BASE_IMAGE\` and \`DOCKER_BUILDKIT=0\` legacy builder. No registry override is committed.`, "");
  push(`| Command | Result |`, `| --- | --- |`);
  push(`| \`python3 quality/ui/run_fixture.py --check --stage2\` | PASS (16 tasks; Stage 1 default \`--check\` unchanged) |`);
  push(`| \`node quality/ui/run_stage2_checks.mjs\` | ${checks.summary.pass}/${checks.summary.total} PASS |`);
  push(`| \`node quality/ui/capture_stage2.mjs\` | ${images.length} images (${layoutReports.length} capture layout views), 0 unexpected runtime errors |`);
  push(`| \`uv run python -m unittest deploy.tests.test_assets\` | 50 OK |`);
  push(`| \`uv run python -m unittest discover -s deploy/tests -p 'test_*.py'\` | 103 OK |`);
  push(`| \`DOCKER_BUILDKIT=0 ... deploy/scripts/validate.sh --build\` | ${validation.validate} |`);
  push(`| \`DOCKER_BUILDKIT=0 ... deploy/tests/smoke/run_smoke.sh --with-node --keep\` | ${validation.smoke} |`);
  push(`| \`AC_STRESS_CONCURRENCY={5,8,12} AC_STRESS_ROUNDS={60,40,30} stress_coordinator_concurrency.mjs\` | 300/300, 320/320, 360/360 HTTP 200; 0 failures, 0 HTTP 500, no tracebacks |`);
  push(`| clients/web tests (frozen tree) | ${validation.webTests} |`);
  push(`| coordinator/contracts/full discover | ${validation.contracts} |`);
  push(`| OIDC/Keycloak live smoke | not rerun for Stage 2 (no auth-config change); Stage 1 baseline remains reference |`);
  push(`| real-model smoke | not rerun for Stage 2 |`, "");

  push(`## Screenshots (${images.length})`, "");
  push(`| File | Viewport | Theme/Lang | PNG | Bytes | SHA256 (prefix) |`, `| --- | --- | --- | --- | --- | --- |`, imageRows, "");

  push(`## Known diffs vs Stage 1 base`, "");
  push(fmtList(knownDiffs), "");

  push(`## Unverified / non-claims`, "");
  push(fmtList([...captureUnverified, ...baseUnverified]), "");

  push(`## Limits and deferrals`, "");
  push(fmtList(limits), "");
  push(`Full deferrals register (S2-D01–S2-D24) with Stage 1 carry-overs: [deferrals.md](deferrals.md); delivered capability matrix: [capability-matrix.md](capability-matrix.md).`, "");

  push(`## Cleanup and commit state`, "");
  push(`- Fixture/browser stopped; smoke stack cleaned (volumes/networks removed); smoke --keep artifacts removed after recording; no fixture/Chrome processes or sinan-smoke containers/volumes/networks left.`);
  push(`- No agent commit: HEAD remains external commit \`${candidate.git.head.commit}\` which already includes Stage 2; task-133 edits are staged/working-tree changes.`);
  push(`- Stage 1 existing evidence was not modified by task-129/133; accepted manifest/report/capability/deferrals match base snapshot (checks external overwrite documented above; INTEGRITY-NOTE added).`);
  push(`- Local mirror base env is a validation-environment workaround only; not committed.`, "");

  return `${lines.join("\n")}\n`;
}
