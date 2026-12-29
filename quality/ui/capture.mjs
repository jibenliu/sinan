#!/usr/bin/env node
/*
 * Dev-only Stage 1 screenshot matrix + manifest.
 *
 * Captures the primary Stage 1A screens at:
 *   1440x900 + 390x844 × light/dark × zh/en
 * plus 1024x768 light/en spot checks.
 *
 * Each shot is asserted for: no horizontal overflow, no clipped primary
 * controls, 44px mobile touch targets, no page/console errors. Screenshots
 * are rendered with deterministic fixture IDs/timestamps + Playwright fixed
 * clock + reduced-motion + blocked service workers, with animations disabled
 * and the active element blurred. No app code is modified.
 *
 * Writes evidence under --out <dir> (defaults to the Stage 1 evidence directory)
 * and exits non-zero if any assertion fails.
 */

import fs from "node:fs";
import fsp from "node:fs/promises";
import path from "node:path";

import {
  EVIDENCE_DIR as STAGE1_DIR,
  FIXED_VIEWPORTS,
  freezeClock,
  environmentInfo,
  gitBaseline,
  loadTestBaseline,
  hashTree,
  layoutAudit,
  launchBrowser,
  openActorPage,
  pngDimensions,
  relPath,
  screenshot,
  settle,
  startFixture,
  urlFor,
  waitForConsole,
  writeJson,
} from "./lib/harness.mjs";
import {
  STAGE_1A_SCREENS,
  STAGE_1B_SCREENS,
  matrixViewports,
  screenQuery,
  spotViewport,
  waitForScreen,
} from "./lib/screens.mjs";
import {
  showAdvancedWizard,
  prepareWizardScreen,
} from "./lib/wizard.mjs";

const ARGS = process.argv.slice(2);
const output = ARGS.includes("--out") ? ARGS[ARGS.indexOf("--out") + 1] : STAGE1_DIR;
if (!output || output.startsWith("--")) throw new Error("--out requires a directory");
const EVIDENCE_DIR = path.resolve(output);
const CAPTURE_1B = ARGS.includes("--with-1b");
const ONLY_1B = ARGS.includes("--only-1b");
const KEEP = ARGS.includes("--keep");
const ONLY_SCREEN = ARGS.includes("--screen") ? ARGS[ARGS.indexOf("--screen") + 1] : null;

const fixture = await startFixture();
const state = fixture.state;
const baseline = gitBaseline();
const testBaseline = loadTestBaseline();
const environment = environmentInfo();
const { browser, version: browserVersion } = await launchBrowser();
const startedAt = new Date().toISOString();
const images = [];
const failures = [];
const contextErrors = [];
const layoutReports = [];
const screenRecords = [];
const transientRetries = [];
const expectedRuntimeErrors = [];

async function captureCase({ screen, viewport, theme, lang, kind }) {
  const opened = await openActorPage(browser, state, screen.actor, {
    viewport,
    lang,
    theme,
  });
  const { context, page, diag } = opened;
  try {
    const query = screenQuery({ ...screen, lang, theme }, state);
    query.lang = lang;
    query.theme = theme;
    await page.goto(urlFor(state, query), { waitUntil: "domcontentloaded" });
    if (screen.view === "create") await showAdvancedWizard(page);
    if (screen.prepare === "offline-refresh") {
      await page.waitForFunction(
        () => document.querySelectorAll("[data-needs-row]").length === 3,
        { timeout: 20000 }
      );
      await page.waitForTimeout(350);
      await page.route("**/api/v1/**", (route) =>
        route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ code: "UNAVAILABLE", message: "simulated offline refresh" }),
        })
      );
      await page.locator("#consoleRefresh").click();
    } else if (screen.prepare) {
      await prepareWizardScreen(page, screen, { lang });
    }
    try {
      await waitForScreen(page, screen, state);
    } catch (error) {
      throw new Error(
        `${error.message}; diag=${JSON.stringify({
          url: page.url(),
          pageErrors: diag.pageErrors,
          consoleErrors: diag.consoleErrors,
          httpErrors: diag.httpErrors,
          requestFailures: diag.requestFailures.map((entry) => `${entry.method} ${entry.url} ${entry.error}`),
        })}`
      );
    }
    await settle(page, { waitMs: 550 });
    const layout = await layoutAudit(page);
    // Freeze the clock and remove transient focus so captures are deterministic.
    await freezeClock(page, state);
    await page.evaluate((scrollTarget) => {
      try {
        if (document.activeElement && document.activeElement.blur) {
          document.activeElement.blur();
        }
        if (scrollTarget) {
          const target = document.querySelector(scrollTarget);
          if (target) {
            target.scrollIntoView({ block: "start" });
            return;
          }
        }
        window.scrollTo(0, 0);
      } catch {
        // ignore
      }
    }, screen.scrollTo || null);
    await page.waitForTimeout(180);
    const stateLabel = screen.state;
    const filename = `${viewport.name}-${theme}-${lang}-${stateLabel}.png`;
    const filePath = path.join(EVIDENCE_DIR, screen.name, filename);
    const shot = await screenshot(page, filePath, { fullPage: false });
    const dims = pngDimensions(filePath);
    const errors = {
      pageErrors: diag.pageErrors,
      consoleErrors: diag.consoleErrors,
      requestFailures: diag.requestFailures.filter(
        (entry) => !/favicon/i.test(entry.url)
      ),
      httpErrors: diag.httpErrors.filter((entry) => !/favicon/i.test(entry.url)),
    };
    const retryableRuntime =
      errors.requestFailures.some((entry) =>
        /ERR_CONNECTION_RESET|ERR_CONNECTION_REFUSED|ERR_EMPTY_RESPONSE|ERR_SOCKET_NOT_CONNECTED/.test(entry.error || "")
      ) ||
      errors.consoleErrors.some((text) =>
        /ERR_CONNECTION_RESET|ERR_CONNECTION_REFUSED|ERR_EMPTY_RESPONSE|ERR_SOCKET_NOT_CONNECTED/.test(text || "")
      );
    if (retryableRuntime) {
      // Transient socket reset while loading static assets/API under rapid
      // context churn (Python webserver default listen backlog is 5; the
      // coordinator backlog was raised to 128 in task-123). Retry this shot
      // once/twice rather than keeping a corrupt screenshot.
      throw new Error(
        `RETRYABLE_RUNTIME ${screen.name}/${viewport.name}/${theme}/${lang}: ${JSON.stringify(errors)}`
      );
    }
    const expectedConsolePattern = screen.expectedConsoleErrorPattern
      ? new RegExp(screen.expectedConsoleErrorPattern)
      : null;
    const expectedHttp = new Set(screen.expectedHttpStatuses || []);
    const expected = {
      consoleErrors: expectedConsolePattern
        ? errors.consoleErrors.filter((text) => expectedConsolePattern.test(text || ""))
        : [],
      httpErrors: errors.httpErrors.filter((entry) => expectedHttp.has(entry.status)),
    };
    const unexpected = {
      pageErrors: errors.pageErrors,
      consoleErrors: expectedConsolePattern
        ? errors.consoleErrors.filter((text) => !expectedConsolePattern.test(text || ""))
        : errors.consoleErrors,
      requestFailures: errors.requestFailures,
      httpErrors: errors.httpErrors.filter((entry) => !expectedHttp.has(entry.status)),
    };
    if (expected.consoleErrors.length || expected.httpErrors.length) {
      expectedRuntimeErrors.push({
        screen: screen.name,
        viewport: viewport.name,
        theme,
        lang,
        expected: {
          consoleErrors: expected.consoleErrors.length,
          httpStatuses: expected.httpErrors.map((entry) => entry.status),
          urls: expected.httpErrors.map((entry) => entry.url).slice(0, 8),
        },
      });
    }
    if (
      unexpected.pageErrors.length ||
      unexpected.consoleErrors.length ||
      unexpected.requestFailures.length ||
      unexpected.httpErrors.length
    ) {
      contextErrors.push({ screen: screen.name, viewport: viewport.name, theme, lang, errors: unexpected });
      failures.push(`runtime errors on ${screen.name}/${viewport.name}/${theme}/${lang}: ${JSON.stringify(unexpected)}`);
    }
    if (layout.horizontalOverflow) {
      failures.push(`${screen.name}/${viewport.name}/${theme}/${lang}: horizontal overflow ${layout.overflowPx}px`);
    }
    if (layout.primaryClipped.length > 0) {
      failures.push(
        `${screen.name}/${viewport.name}/${theme}/${lang}: clipped primary controls ${JSON.stringify(layout.primaryClipped.map((c) => c.text || c.id || c.cls))}`
      );
    }
    if (layout.topbarOverlaps.length > 0) {
      failures.push(
        `${screen.name}/${viewport.name}/${theme}/${lang}: topbar control overlap ${JSON.stringify(layout.topbarOverlaps.map((o) => ({ a: o.a.text || o.a.id, b: o.b.text || o.b.id, w: o.overlap.width })))}`
      );
    }
    if (
      layout.contentLayout &&
      layout.contentLayout.hidden === false &&
      (!layout.contentLayout.fullWidth || !layout.contentLayout.leftAligned)
    ) {
      failures.push(
        `${screen.name}/${viewport.name}/${theme}/${lang}: console content not full-width (ratio=${layout.contentLayout.widthRatio}, main=${JSON.stringify(layout.contentLayout.main)}, view=${JSON.stringify(layout.contentLayout.view)})`
      );
    }
    if (viewport.width === 390 && layout.smallConsoleTargets.length > 0) {
      failures.push(
        `${screen.name}/${viewport.name}/${theme}/${lang}: <44px console touch targets ${JSON.stringify(layout.smallConsoleTargets.map((c) => ({ text: c.text, id: c.id, w: c.rect.width, h: c.rect.height })))}`
      );
    }
    layoutReports.push({
      screen: screen.name,
      viewport: viewport.name,
      theme,
      lang,
      horizontalOverflow: layout.horizontalOverflow,
      overflowPx: layout.overflowPx,
      primaryClipped: layout.primaryClipped.length,
      smallTargets: layout.smallTargets.map((item) => ({
        text: item.text,
        id: item.id,
        w: item.rect.width,
        h: item.rect.height,
        inLegacy: item.inLegacy,
      })),
      smallConsoleTargets: layout.smallConsoleTargets.length,
      smallLegacyTargets: layout.smallLegacyTargets.length,
      focusables: layout.focusableCount,
      landmarks: layout.landmarks,
      topbarOverlaps: layout.topbarOverlaps.length,
      contentLayout: layout.contentLayout,
    });
    const record = {
      screen: screen.name,
      state: stateLabel,
      kind,
      viewport: viewport.name,
      width: viewport.width,
      height: viewport.height,
      theme,
      lang,
      actor: screen.actor,
      actorSubject: state.actors[screen.actor].subject,
      query,
      url: urlFor(state, query),
      description: screen.description,
      path: path.posix.join(screen.name, filename),
      bytes: shot.bytes,
      sha256: shot.sha256,
      imageDimensions: dims,
      fullPage: false,
      knownDiffs: [],
      layout: {
        horizontalOverflow: layout.horizontalOverflow,
        overflowPx: layout.overflowPx,
        clippedPrimaryControls: layout.primaryClipped.length,
        topbarOverlaps: layout.topbarOverlaps.length,
        contentLayout: layout.contentLayout,
        smallTouchTargets: layout.smallTargets.length,
        focusableCount: layout.focusableCount,
        landmarks: layout.landmarks,
      },
    };
    images.push(record);
    console.log(
      `  [${kind}] ${screen.name} ${viewport.name} ${theme}/${lang} -> ${shot.path} sha256=${shot.sha256.slice(0, 12)} (${shot.bytes}B)`
    );
    return record;
  } finally {
    await context.close();
  }
}

async function captureCaseWithRetry(params, attempt = 0) {
  try {
    return await captureCase(params);
  } catch (error) {
    const message = String(error && error.message ? error.message : error);
    if (
      !/^(RETRYABLE_RUNTIME|screen wait failed|console did not become ready|page\.goto)/.test(message)
    ) {
      throw error;
    }
    if (attempt >= 2) throw error;
    transientRetries.push({
      screen: params.screen.name,
      viewport: params.viewport.name,
      theme: params.theme,
      lang: params.lang,
      kind: params.kind,
      attempt: attempt + 1,
      error: message.slice(0, 1600),
    });
    console.warn(
      `  [retry ${attempt + 1}] ${params.screen.name} ${params.viewport.name} ${params.theme}/${params.lang}: transient error, retrying`
    );
    await new Promise((resolve) => setTimeout(resolve, 1500));
    return captureCaseWithRetry(params, attempt + 1);
  }
}

let fatalError = null;
let manifest = null;
try {
  const viewports = matrixViewports();
  const spot = spotViewport();
  const screens = ONLY_1B
    ? []
    : ONLY_SCREEN
      ? STAGE_1A_SCREENS.filter((screen) => screen.name === ONLY_SCREEN)
      : STAGE_1A_SCREENS;
  if (ONLY_SCREEN) {
    const matches1a = screens.length > 0;
    const matches1b = STAGE_1B_SCREENS.some((screen) => screen.name === ONLY_SCREEN);
    if (!matches1a && !matches1b) throw new Error(`no screens matched --screen=${ONLY_SCREEN}`);
  }
  const oneBScreens = ONLY_1B
    ? ONLY_SCREEN
      ? STAGE_1B_SCREENS.filter((screen) => screen.name === ONLY_SCREEN)
      : STAGE_1B_SCREENS
    : CAPTURE_1B
      ? ONLY_SCREEN
        ? STAGE_1B_SCREENS.filter((screen) => screen.name === ONLY_SCREEN)
        : STAGE_1B_SCREENS
      : ONLY_SCREEN
        ? STAGE_1B_SCREENS.filter((screen) => screen.name === ONLY_SCREEN)
        : [];

  if (screens.length) {
    console.log(
      "capturing Stage 1A matrix (1440x900 + 390x844 × light/dark × zh/en + 1024x768 light/en spot)..."
    );
  }
  for (const screen of screens) {
    for (const viewport of viewports) {
      for (const theme of ["light", "dark"]) {
        for (const lang of ["zh", "en"]) {
          await captureCaseWithRetry({ screen, viewport, theme, lang, kind: "full" });
        }
      }
    }
    await captureCaseWithRetry({ screen, viewport: spot, theme: "light", lang: "en", kind: "spot" });
  }

  // Stage 1B wizard screens (only when defined/pinned after task-121).
  if (oneBScreens.length > 0) {
    console.log(`capturing Stage 1B matrix (${oneBScreens.length} screens)...`);
    for (const screen of oneBScreens) {
      for (const viewport of viewports) {
        for (const theme of ["light", "dark"]) {
          for (const lang of ["zh", "en"]) {
            await captureCaseWithRetry({ screen, viewport, theme, lang, kind: "1b" });
          }
        }
      }
      await captureCaseWithRetry({ screen, viewport: spot, theme: "light", lang: "en", kind: "1b-spot" });
    }
  }

  // Read checks results if already present.
  let checksSummary = null;
  try {
    const checksPath = path.join(EVIDENCE_DIR, "checks.json");
    const checks = JSON.parse(await fsp.readFile(checksPath, "utf8"));
    checksSummary = {
      path: "checks.json",
      generatedAt: checks.generatedAt,
      summary: checks.summary,
      failedChecks: (checks.failedChecks || []).map((item) => ({
        id: item.id,
        priority: item.priority,
        error: item.error,
      })),
      axe: checks.axe
        ? {
            ran: checks.axe.ran,
            totals: checks.axe.totals,
            seriousOrCritical: (checks.axe.totals?.critical || 0) + (checks.axe.totals?.serious || 0),
          }
        : null,
    };
  } catch {
    checksSummary = { path: "checks.json", missing: true };
  }

  const matrix = {
    stage1aScreens: screens.map((screen) => ({
      name: screen.name,
      state: screen.state,
      actor: screen.actor,
      description: screen.description,
    })),
    stage1bScreens: oneBScreens.map((screen) => ({
      name: screen.name,
      state: screen.state,
      actor: screen.actor,
      description: screen.description,
    })),
    fullMatrix: {
      viewports: viewports.map((v) => v.name),
      themes: ["light", "dark"],
      langs: ["zh", "en"],
      crossProductPerScreen: viewports.length * 2 * 2,
    },
    spotMatrix: {
      viewport: spot.name,
      themes: ["light"],
      langs: ["en"],
      perScreen: 1,
    },
    expectedImages:
      (screens.length + oneBScreens.length) * (viewports.length * 2 * 2 + 1),
    imageCount: images.length,
    stage1b: oneBScreens.length > 0 ? "included" : "not-included",
  };
  const uniqueHashes = new Set(images.map((image) => image.sha256));
  const fullCount = images.filter((image) => image.kind === "full").length;
  const spotCount = images.filter((image) => image.kind === "spot").length;
  const oneBCount = images.filter((image) => image.kind === "1b").length;
  const oneBSpotCount = images.filter((image) => image.kind === "1b-spot").length;
  const includes1b = oneBScreens.length > 0;
  if (images.length !== matrix.expectedImages) {
    failures.push(`expected ${matrix.expectedImages} images, captured ${images.length}`);
  }
  if (uniqueHashes.size < images.length) {
    failures.push(`only ${uniqueHashes.size}/${images.length} unique image hashes (suspicious identical screenshots)`);
  }

  const unverified = [
    ...(includes1b
      ? [
          "Stage 1B wizard screenshots cover the primary step states (custom requirement step 1/2, question card, dual-approval pack step 2/3/4, advanced JSON); fallback, unknown-field and create-error states are verified by run_checks.mjs, not captured as separate images. The 1B matrix is 1440/390 × light/dark × zh/en + 1024 light/en spot.",
        ]
      : ["Wizard screenshots are available with --with-1b."]),
    "Real IdP / Caddy / OIDC boundary: the fixture runs the real web client in trusted-header mode on loopback with Playwright-injected trusted headers; the full OIDC/Caddy/keycloak chain is covered by deploy smokes.",
    "The configured Chromium browser runs headless at deviceScaleFactor 1. Other browsers and scale factors are unverified.",
    "No visual regression baseline exists; these screenshots establish the Stage 1 baseline. Pixel diffs across OS/font stacks/GPU rasterization are not compared.",
    "Screenshots are viewport captures (1440×900, 390×844, 1024×768), not full-page composites; below-the-fold content is exercised by DOM checks in run_checks.mjs (legacy cards, preview, choices, panels).",
    "Service workers are blocked and animations/caret disabled for deterministic captures; PWA/service-worker behavior is covered by clients/web tests, not browser-captured. Error/offline UI states are captured (`error-invalid-deep-link` malformed deep link; `error-offline` stale-data banner after simulated 503 refresh with expected errors whitelisted in manifest).",
    "No real node-runner/model turn is executed: task phases and approvals come from the real coordinator API + node-protocol simulation + E2 evidence bundles; N10 online/N3 offline are simulated heartbeats.",
    "Automated axe-core rules only (WCAG 2 A/AA + best-practice); no manual screen-reader, zoom/reflow, forced-colors or native mobile keyboard audit.",
    "1024×768 is a light/en spot check only, not a full dark/zh cross-product; 1440/390 full cross-product is captured.",
    "OS/browser font rendering may differ from other machines; manifest records browser version and SHA256 of each capture for this environment.",
  ];
  const knownDiffs = [
    "Fixture IDs (task-1..task-7, approval-1..approval-5, cmd-*, run-*) are deterministic via SequenceIdGenerator; timestamps/relative labels are anchored to the fixed fixture clock 2026-12-24T08:09:30Z via Playwright clock.",
    "No visual-diff baseline: these screenshots establish the Stage 1 baseline; this list records capture conventions and known visual debt, not pixel deltas against an earlier build.",
    "Time rendering: the fixture clock instant is 2026-12-24T08:09:30Z and UI timestamps are UTC values; the browser context timezone is Asia/Shanghai (local capture time), so screenshots show UTC clock values such as 2026-12-24 08:05 UTC, not browser-local wall time. Needs labels distinguish Created vs Updated by server field.",
    "Empty project P10 renders one empty-state block (no duplicate rows/panels); P9 views render fixture rows; 1024×768 captures are light/en spot checks only.",
  ];
  const limits = [
    "Trusted headers are injected by Playwright contexts on loopback; the fixture is dev-only and must never be used in production or as a security boundary.",
    "The fixture seeds only through real coordinator HTTP API / node protocol / signed GitHub intake HTTP calls; no direct SQLite inserts or fake rows.",
    "The fixture uses a test-only GitHub webhook secret and node token; the real GitHub/token configuration is covered by deploy smokes.",
    "`error-offline` deliberately simulates an offline refresh by fulfilling `/api/v1/**` with 503 after initial load; those 3 expected HTTP 503s + matching browser console resource messages are whitelisted for that screen only and recorded in assertions.expectedRuntimeErrors (unexpected errors still fail capture).",
  ];

  manifest = {
    schemaVersion: "1",
    stage: includes1b ? "1A+1B" : "1A",
    kind: "ui-stage1-screenshot-manifest",
    capturedAt: new Date().toISOString(),
    captureStartedAt: startedAt,
    tool: "quality/ui/capture.mjs",
    base: baseline.base,
    candidate: baseline.candidate,
    testBaseline,
    environment,
    browserVersion,
    fixture: {
      fixedNow: state.fixedNow,
      baseNow: state.baseNow,
      timezone: state.timezone,
      populatedProject: state.populatedProject,
      emptyProject: state.emptyProject,
      actors: Object.fromEntries(
        Object.entries(state.actors).map(([name, actor]) => [
          name,
          {
            subject: actor.subject,
            projects: actor.projects,
            roles: actor.roles,
          },
        ])
      ),
      tasks: state.tasks,
      verification: state.verification,
      seedMethod: "real coordinator HTTP API + node protocol + signed GitHub webhook intake; no direct DB inserts",
      serverMode: "real concurrent ThreadingHTTPServer; no app.handle serialization",
      commands: {
        check: "python3 quality/ui/run_fixture.py --check",
        capture: "node quality/ui/capture.mjs",
      },
    },
    matrix,
    images,
    assertions: {
      totalImages: images.length,
      fullImages: fullCount,
      spotImages: spotCount,
      oneBImages: oneBCount,
      oneBSpotImages: oneBSpotCount,
      uniqueImageHashes: uniqueHashes.size,
      layout: {
        horizontalOverflowViews: layoutReports.filter((r) => r.horizontalOverflow).length,
        clippedPrimaryControlViews: layoutReports.filter((r) => r.primaryClipped > 0).length,
        topbarOverlapViews: layoutReports.filter((r) => r.topbarOverlaps > 0).length,
        contentNotFullWidthViews: layoutReports.filter(
          (r) => r.contentLayout && r.contentLayout.hidden === false && (!r.contentLayout.fullWidth || !r.contentLayout.leftAligned)
        ).length,
        mobileSmallTouchTargetViews: layoutReports.filter(
          (r) => r.viewport.startsWith("390") && r.smallConsoleTargets > 0
        ).length,
        mobileLegacySmallTargetViews: layoutReports.filter(
          (r) => r.viewport.startsWith("390") && r.smallLegacyTargets > 0
        ).length,
        desktopSmallTargetViews: layoutReports.filter(
          (r) => !r.viewport.startsWith("390") && r.smallConsoleTargets > 0
        ).length,
        mobileLegacySmallTargetSample: layoutReports
          .filter((r) => r.viewport.startsWith("390") && r.smallLegacyTargets > 0)
          .slice(0, 2)
          .map((r) => ({
            screen: r.screen,
            targets: r.smallTargets.filter((t) => t.inLegacy).slice(0, 8),
          })),
        mobileViews: layoutReports.filter((r) => r.viewport.startsWith("390")).length,
        reports: layoutReports,
      },
      runtimeErrors: contextErrors,
      expectedRuntimeErrors,
      transientRetries,
      failedAssertions: failures,
      passed: failures.length === 0,
    },
    checks: checksSummary,
    knownDiffs,
    unverified,
    limits,
    cleanup: {
      fixtureTempDirRemoved: !fixture.reused,
      browserClosed: true,
      kept: KEEP,
      note: "Browser closed and fixture stopped in finally; temp dirs/logs removed unless --keep.",
    },
    noCommit: true,
  };

  await writeJson(path.join(EVIDENCE_DIR, "manifest.json"), manifest);

  // Human-readable report.md
  const reportLines = [];
  reportLines.push(`# UI Stage 1C evidence — Stage ${includes1b ? "1A + 1B" : "1A"} browser harness`);
  reportLines.push("");
  reportLines.push(`Generated: ${manifest.capturedAt} (local capture; fixture clock ${state.fixedNow}, ${state.timezone})`);
  reportLines.push("");
  reportLines.push("## Status");
  reportLines.push("");
  reportLines.push(
    `- Screenshots: **${images.length}** (${fullCount} 1A full: 1440×900 + 390×844 × light/dark × zh/en; ${spotCount} 1A spot: 1024×768 light/en${includes1b ? `; ${oneBCount} 1B full + ${oneBSpotCount} 1B spot` : ""}).`
  );
  reportLines.push(`- Layout assertions: ${failures.length === 0 ? "**all pass**" : "**FAILURES**"}; horizontal overflow views: ${manifest.assertions.layout.horizontalOverflowViews}; clipped primary controls: ${manifest.assertions.layout.clippedPrimaryControlViews}; mobile <44px target views: ${manifest.assertions.layout.mobileSmallTouchTargetViews}.`);
  reportLines.push(`- Runtime errors: ${contextErrors.length}.`);
  reportLines.push(`- Expected simulated errors (offline state, whitelisted per screen): ${expectedRuntimeErrors.length} view(s), ${expectedRuntimeErrors.reduce((sum, item) => sum + (item.expected.httpStatuses || []).length, 0)} HTTP 503(s) + matching console messages.`);
  if (checksSummary?.summary) reportLines.push(`- [Automated checks](checks.json) (${checksSummary.summary.pass} passed, ${checksSummary.summary.fail} failed, ${checksSummary.summary.skip} skipped; axe critical+serious=${checksSummary.axe?.seriousOrCritical ?? "n/a"}).`);
  reportLines.push(
    includes1b
      ? `- Stage 1B wizard shots: included (${oneBScreens.map((screen) => `\`${screen.name}\``).join(", ")}).`
      : "- Stage 1B wizard shots: not included in this capture."
  );
  reportLines.push("");
  reportLines.push("## Base and candidate provenance");
  reportLines.push("");
  reportLines.push(`- Stage 0 tree: \`${baseline.base.tree}\`. HEAD: \`${baseline.base.commit || "unavailable"}\`.`);
  reportLines.push(`- Tracked changes from Stage 0: ${baseline.candidate.baseToWorkingTree.shortstat || "none"}.`);
  reportLines.push("");
  reportLines.push("| Working-tree digest | Files | Bytes | SHA256 |");
  reportLines.push("| --- | --- | --- | --- |");
  for (const [name, digest] of Object.entries(baseline.candidate.workingTreeDigests)) {
    reportLines.push(`| ${name} | ${digest.files} | ${digest.bytes} | \`${digest.sha256}\` |`);
  }
  reportLines.push("");
  reportLines.push("## Matrix");
  reportLines.push("");
  reportLines.push(`- Screens (${screens.length}): ${screens.map((screen) => `\`${screen.name}\` (${screen.state})`).join(", ")}.`);
  if (includes1b) {
    reportLines.push(
      `- 1B screens (${oneBScreens.length}): ${oneBScreens.map((screen) => `\`${screen.name}\` (${screen.state})`).join(", ")}.`
    );
  }
  reportLines.push("- Full: `1440x900`, `390x844` × `light`, `dark` × `zh`, `en`; spot: `1024x768` light/en.");
  reportLines.push("- Actors: `carol` (P9 approver) for populated/workspace/overview/nodes/settings; `operator` (P9,P10) for P10 empty.");
  reportLines.push("- Fixture: P9 = 7 tasks (2 DONE incl. GitHub issue-origin; 1 RUNNING; 1 QUEUED; 3 AWAITING_ACCEPTANCE with pending FINAL approvals: N=1, N=2 0/2, N=2 1/2 partial), P10 empty; N10 online / N3 offline; real coordinator HTTP + node-protocol + signed GitHub intake seeding, deterministic SequenceIdGenerator + fixed clock; preview bound in E2 for pending approvals.");
  reportLines.push("");
  reportLines.push("## Screenshots");
  reportLines.push("");
  reportLines.push("| Screen | State | Viewport | Theme | Lang | Actor | SHA256 (12) | Bytes |");
  reportLines.push("| --- | --- | --- | --- | --- | --- | --- | --- |");
  for (const image of images) {
    reportLines.push(
      `| ${image.screen} | ${image.state} | ${image.viewport} | ${image.theme} | ${image.lang} | ${image.actor} | \`${image.sha256.slice(0, 12)}\` | ${image.bytes} |`
    );
  }
  reportLines.push("");
  reportLines.push("Paths under the output directory follow `<screen>/<viewport>-<theme>-<lang>-<state>.png`; SHA256, URLs, layout and runtime assertions are in [manifest.json](manifest.json).");
  reportLines.push("");
  if (checksSummary?.failedChecks?.length) {
    reportLines.push("## Failed checks / defects");
    reportLines.push("");
    for (const item of checksSummary.failedChecks) {
      reportLines.push(`- **${item.priority} ${item.id}**: ${item.error}`);
    }
    reportLines.push("");
  }
  if (failures.length) {
    reportLines.push("## Capture assertion failures");
    reportLines.push("");
    for (const failure of failures) reportLines.push(`- ${failure}`);
    reportLines.push("");
  }
  reportLines.push("## Unverified / limits");
  reportLines.push("");
  for (const item of unverified) reportLines.push(`- ${item}`);
  reportLines.push("");
  reportLines.push("## Known diffs");
  reportLines.push("");
  for (const item of knownDiffs) reportLines.push(`- ${item}`);
  reportLines.push("");
  reportLines.push("## Additional limits");
  reportLines.push("");
  for (const item of limits) reportLines.push(`- ${item}`);
  reportLines.push("");
  reportLines.push("## Cleanup");
  reportLines.push("");
  reportLines.push("- Fixture/browser processes stopped in `finally`; temp fixture dir removed; `.smoke` removed when empty; no app edits; no commit.");
  await fsp.writeFile(path.join(EVIDENCE_DIR, "report.md"), `${reportLines.join("\n")}\n`, "utf8");

  console.log(
    `\ncapture complete: ${images.length} images (${fullCount} full, ${spotCount} spot), ${uniqueHashes.size} unique hashes; assertions ${failures.length === 0 ? "PASS" : "FAIL"}`
  );
  for (const failure of failures) console.log(`  FAIL: ${failure}`);
  console.log(`manifest: ${relPath(path.join(EVIDENCE_DIR, "manifest.json"))}`);
  console.log(`report:   ${relPath(path.join(EVIDENCE_DIR, "report.md"))}`);
} catch (error) {
  fatalError = error;
  console.error("FATAL:", error && error.stack ? error.stack : error);
  failures.push(String(error && error.message ? error.message : error));
} finally {
  try {
    await browser.close();
  } catch {
    // ignore
  }
  try {
    await fixture.stop();
  } catch {
    // ignore
  }
}

if (fatalError || failures.length > 0) process.exitCode = 1;
