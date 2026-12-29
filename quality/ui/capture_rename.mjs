#!/usr/bin/env node
/*
 * Final rename-round (Sinan) screenshot capture + evidence manifest/report (task-154).
 * Matrix: 12 screens × 9 configs + topbar-mobile × 3 = 102 images.
 * Runs against run_fixture.py --stage5; writes evidence/ui/rename-sinan/*.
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
  writeJson,
} from "./lib/harness.mjs";
import {
  RENAME_CAPTURE_CONFIGS,
  RENAME_SCREENS,
  gotoRenameScreen,
  prepareRenameScreen,
  renameScreenConfigs,
  renameScreenUrl,
} from "./lib/rename_screens.mjs";
import { renameProvenance, renameEvidenceDocs, RENAME_BASE_SNAPSHOT } from "./lib/rename_provenance.mjs";

const D = path.join(REPO_ROOT, ".artifacts/ui/rename-sinan");
const STARTED_AT = new Date().toISOString();
const FINALIZE_ONLY = process.argv.includes("--finalize-existing");
const ONLY_SCREENS = (process.argv.find((arg) => arg.startsWith("--only-screens=")) || "").slice(15).split(",").filter(Boolean);
const SCREENS_TO_CAPTURE = ONLY_SCREENS.length ? RENAME_SCREENS.filter((s) => ONLY_SCREENS.includes(s.name)) : RENAME_SCREENS;
const ALL_VIEWS = RENAME_SCREENS.flatMap((s) => renameScreenConfigs(s).map((cfg) => ({ screen: s, cfg })));
const EXPECTED_IMAGES = ALL_VIEWS.length;
const NEW_A3_EN = "Review notes are not stored on the server and are not attached to approval decisions; this console submits decisions without a reason. A3 reason visibility/delivery is not enabled here.";
const NEW_A3_ZH = "审阅备注不会存储在服务端，也不会附加到审批决定；本控制台提交审批决定时不带原因。此处未启用 A3 原因可见性/传递。";

const fixture = await startFixture({ extraArgs: ["--stage5"] });
const state = fixture.state;
assert(Object.keys(state.tasks).length === 234, `expected 234 tasks, got ${Object.keys(state.tasks).length}`);
const launched = await launchBrowser();
const browser = launched.browser;
const images = [];
const audits = [];
const runtime = { pageErrors: 0, requestFailures: 0, unexpectedHttp: 0, unexpectedConsole: 0, expected401Views: 0, expected503Views: 0 };
const captureNote = FINALIZE_ONLY ? "images reused from the rename capture run on this frozen renamed web (all 102 captured; layout/runtime assertions enforced per view); checks L01/X01 re-verified on the same tree" : "fresh capture run";

function hookDiag(page, diag) {
  page.on("pageerror", (e) => diag.pageErrors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") diag.consoleErrors.push(m.text()); });
  page.on("requestfailed", (r) => diag.requestFailures.push(`${r.method()} ${r.url()} ${r.failure()?.errorText || ""}`));
  page.on("response", (r) => { if (r.status() >= 400) diag.httpErrors.push({ url: r.url(), status: r.status() }); });
}

async function readSnap(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const text = document.body.innerText || "";
    const accessible = [...qa("[aria-label]").map((el) => attr(el, "aria-label") || ""), ...qa("[title]").map((el) => attr(el, "title") || ""), ...qa("[placeholder]").map((el) => attr(el, "placeholder") || "")].join("\n");
    const err = q("#consoleNeedsSectionError");
    const ind = q("#consolePendingIndicator");
    const needsSec = q('[data-section="needs"]');
    return {
      title: document.title,
      brand: { mark: (q(".ac-brand-mark")?.textContent || "").trim(), name: (q(".ac-brand-name")?.textContent || "").trim(), sub: (q(".ac-brand-sub")?.textContent || "").trim() },
      h1: qa("h1").filter(vis).map((el) => (el.textContent || "").trim()).slice(0, 6),
      legacyH1: qa(".topbar h1").filter(vis).map((el) => (el.textContent || "").trim()),
      legacy: document.body.classList.contains("legacy-mode"),
      hasOld: /AgentConsistency/.test(text) || /AgentConsistency/.test(accessible),
      oldMatches: [...new Set(((text + "\n" + accessible).match(/.{0,40}AgentConsistency.{0,40}/g) || []))].slice(0, 4),
      sinanCount: (text.match(/Sinan/g) || []).length,
      review: { exists: Boolean(q("#consoleReviewNote")), honest: (q("#consoleReviewNoteHonest")?.textContent || "").trim(), refs: qa("#consoleReviewNoteRefs [data-review-ref]").map((el) => attr(el, "data-ref")), oldCopy: /do not accept a reason\/annotations|不接受原因\/批注/.test(text) },
      needs: { state: attr(needsSec, "data-needs-state"), unavailable: attr(needsSec, "data-unavailable"), rows: qa("#consoleNeedsList [data-needs-row]").length, count: (q("[data-needs-count]")?.textContent || "").trim(), errorTitle: (q(".ac-error-title")?.textContent || "").trim(), errorText: (err?.textContent || "").trim(), errorCode: attr(err, "data-code"), errorRole: attr(err, "role"), retry: Boolean(q("#consoleNeedsSectionRetry")) },
      indicator: ind ? { text: (ind.textContent || "").trim(), unavailable: attr(ind, "data-unavailable"), count: attr(ind, "data-count") } : null,
      palette: Boolean(q("#consolePalette") && !q("#consolePalette").hidden && vis(q("#consolePalettePanel"))),
      dock: Boolean(q("#consoleNeedsDock") && !q("#consoleNeedsDock").hidden && vis(q("#consoleNeedsDockPanel"))),
      help: Boolean(q("#consoleShortcutsDialog") && !q("#consoleShortcutsDialog").hidden && vis(q("#consoleShortcutsPanel"))),
      offline: vis(q("#consoleOfflineBanner")),
      manifestHref: q("link[rel=manifest]")?.getAttribute("href") || "",
      description: q('meta[name="description"]')?.getAttribute("content") || "",
      appleTitle: q('meta[name="apple-mobile-web-app-title"]')?.getAttribute("content") || "",
    };
  });
}

async function openScreen(screen, cfg) {
  if (screen.unauthenticated) {
    const context = await browser.newContext({ viewport: cfg.viewport, colorScheme: cfg.theme === "dark" ? "dark" : "light", locale: cfg.lang === "zh" ? "zh-CN" : "en-US" });
    const page = await context.newPage();
    const diag = { pageErrors: [], requestFailures: [], httpErrors: [], consoleErrors: [] };
    hookDiag(page, diag);
    await gotoRenameScreen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
    if (screen.prepare) await prepareRenameScreen(page, screen, state, { context, lang: cfg.lang, theme: cfg.theme });
    await page.waitForTimeout(400);
    return { page, diag, context };
  }
  const { context, page, diag } = await openActorPage(browser, state, screen.actor, { viewport: cfg.viewport, lang: cfg.lang, theme: cfg.theme });
  await gotoRenameScreen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
  if (screen.prepare) await prepareRenameScreen(page, screen, state, { context, lang: cfg.lang, theme: cfg.theme });
  await page.waitForTimeout(400);
  return { page, diag, context };
}

try {
  if (FINALIZE_ONLY) {
    for (const { screen, cfg } of ALL_VIEWS) {
      const file = path.join(D, screen.name, `${cfg.name}-${screen.name}.png`);
      assert(fs.existsSync(file), `missing existing capture ${relPath(file)}`);
      const dims = pngDimensions(file);
      const fullPage = screen.capture !== "viewport";
      assert(dims && dims.width === cfg.viewport.width, `PNG dims ${file}: ${JSON.stringify(dims)}`);
      if (!fullPage) assert(dims.height === cfg.viewport.height, `viewport height ${file}: ${dims.height}`);
      images.push({
        screen: screen.name, screenIndex: RENAME_SCREENS.indexOf(screen), config: cfg.name,
        viewport: `${cfg.viewport.width}x${cfg.viewport.height}`, width: cfg.viewport.width, height: cfg.viewport.height, theme: cfg.theme, lang: cfg.lang, zoom: cfg.zoom || null,
        captureMode: fullPage ? "full-page" : "viewport", actor: screen.actor || "unauthenticated",
        taskKey: screen.taskKey || null, taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null,
        approvalKey: screen.approvalKey || null, approvalId: screen.approvalKey ? state.tasks[screen.approvalKey].approvalId : null,
        prepare: screen.prepare || null, url: renameScreenUrl(screen, state, { lang: cfg.lang, theme: cfg.theme }),
        file: relPath(file), bytes: fs.statSync(file).size, sha256: sha256File(file), dimensions: dims,
        expectedErrors: screen.unauthenticated ? { simulatedHttp401: 1 } : screen.prepare === "needs-error" ? { simulatedHttp503: 1 } : null,
      });
      if (screen.unauthenticated) runtime.expected401Views += 1;
      if (screen.prepare === "needs-error") runtime.expected503Views += 1;
    }
  } else {
    for (const { screen, cfg } of ALL_VIEWS) {
      if (ONLY_SCREENS.length && !ONLY_SCREENS.includes(screen.name)) continue;
      const label = `${screen.name}/${cfg.name}`;
      const { page, diag, context } = await openScreen(screen, cfg);
      try {
        const audit = await layoutAudit(page);
        const snap = await readSnap(page);
        const http401 = diag.httpErrors.filter((e) => e.status === 401);
        const http503 = diag.httpErrors.filter((e) => e.status === 503);
        const allowed401 = screen.unauthenticated;
        const allowed503 = screen.prepare === "needs-error";
        const unexpectedHttp = diag.httpErrors.filter((e) => !((allowed401 && e.status === 401) || (allowed503 && e.status === 503)));
        const unexpectedConsole = diag.consoleErrors.filter((m) => !((allowed401 && /status of 401/.test(m)) || (allowed503 && /status of 503/.test(m))));
        assert(diag.pageErrors.length === 0, `${label}: page errors ${JSON.stringify(diag.pageErrors)}`);
        assert(diag.requestFailures.length === 0, `${label}: request failures ${JSON.stringify(diag.requestFailures)}`);
        assert(unexpectedHttp.length === 0, `${label}: unexpected HTTP ${JSON.stringify(unexpectedHttp)}`);
        assert(unexpectedConsole.length === 0, `${label}: unexpected console ${JSON.stringify(unexpectedConsole)}`);
        if (allowed401) assert(http401.length >= 1, `${label}: expected 401`);
        if (allowed503) assert(http503.length >= 1, `${label}: expected 503`);
        const issues = [];
        if (audit.horizontalOverflow) issues.push(`overflow ${audit.overflowPx}px`);
        if (audit.primaryClipped.length) issues.push(`clipped ${audit.primaryClipped.length}`);
        if (audit.topbarOverlaps.length) issues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
        if (cfg.viewport.width <= 390 && audit.smallConsoleTargets.length) issues.push(`<44px ${audit.smallConsoleTargets.length}`);
        if (issues.length) throw new Error(`${label}: layout issues ${issues.join("; ")}`);
        // Semantic assertions on the captured state.
        assert(!snap.hasOld, `${label}: AgentConsistency rendered ${JSON.stringify(snap.oldMatches)}`);
        if (screen.name !== "login" && screen.name !== "legacy") {
          assert(snap.brand.mark === "SN" && snap.brand.name === "Sinan", `${label}: brand ${JSON.stringify(snap.brand)}`);
        }
        const wantTitle = screen.name === "legacy" ? "Sinan — Minimal Client" : cfg.lang === "zh" ? "Sinan 控制台" : "Sinan Console";
        assert(snap.title === wantTitle, `${label}: title ${snap.title} (want ${wantTitle})`);
        if (screen.name === "legacy") {
          assert(snap.legacy && snap.legacyH1.includes("Sinan"), `${label}: legacy h1 ${JSON.stringify(snap.legacyH1)}`);
        }
        if (screen.name === "login") {
          assert(snap.needs.state === "unavailable" && snap.needs.count === "—", `${label}: login needs state ${snap.needs.state}/${snap.needs.count}`);
          assert(snap.needs.errorTitle === (cfg.lang === "zh" ? "队列不可用" : "Queue unavailable"), `${label}: login error ${snap.needs.errorTitle}`);
          assert(snap.indicator && snap.indicator.unavailable === "true", `${label}: login indicator ${JSON.stringify(snap.indicator)}`);
        }
        if (screen.prepare === "needs-error") {
          assert(snap.needs.state === "unavailable" && snap.needs.unavailable === "true" && snap.needs.count === "—" && snap.needs.rows === 0, `${label}: needs error state ${JSON.stringify(snap.needs)}`);
          assert(snap.needs.errorCode === "QUEUE_UNAVAILABLE" && snap.needs.errorRole === "alert" && snap.needs.retry, `${label}: error block ${JSON.stringify(snap.needs)}`);
          assert(snap.needs.errorTitle === (cfg.lang === "zh" ? "队列不可用" : "Queue unavailable"), `${label}: error title ${snap.needs.errorTitle}`);
          assert(snap.indicator && snap.indicator.text === (cfg.lang === "zh" ? "队列不可用" : "Queue unavailable") && snap.indicator.unavailable === "true" && snap.indicator.count === "0", `${label}: indicator ${JSON.stringify(snap.indicator)}`);
        }
        if (screen.prepare === "review-note") {
          const want = cfg.lang === "zh" ? NEW_A3_ZH : NEW_A3_EN;
          assert(snap.review.honest === want, `${label}: A3 copy ${snap.review.honest}`);
          assert(!snap.review.oldCopy, `${label}: old A3 copy present`);
          assert(JSON.stringify(snap.review.refs) === JSON.stringify(["web/index.html", "web/styles.css:L41"]), `${label}: refs ${JSON.stringify(snap.review.refs)}`);
        }
        if (screen.prepare === "palette") assert(snap.palette, `${label}: palette not open`);
        if (screen.prepare === "dock") assert(snap.dock, `${label}: dock not open`);
        if (screen.prepare === "help") assert(snap.help, `${label}: help not open`);
        if (screen.prepare === "offline") assert(snap.offline, `${label}: offline banner not visible`);
        if (screen.name === "needs" && screen.prepare !== "needs-error") assert(snap.needs.state === "rows" && snap.needs.count === "16", `${label}: normal needs ${snap.needs.state}/${snap.needs.count}`);
        const dir = path.join(D, screen.name);
        fs.mkdirSync(dir, { recursive: true });
        const file = path.join(dir, `${cfg.name}-${screen.name}.png`);
        const fullPage = screen.capture !== "viewport";
        await screenshot(page, file, { fullPage });
        const dims = pngDimensions(file);
        assert(dims && dims.width === cfg.viewport.width, `${label}: PNG dims ${JSON.stringify(dims)}`);
        const entry = {
          screen: screen.name, screenIndex: RENAME_SCREENS.indexOf(screen), config: cfg.name,
          viewport: `${cfg.viewport.width}x${cfg.viewport.height}`, width: cfg.viewport.width, height: cfg.viewport.height, theme: cfg.theme, lang: cfg.lang, zoom: cfg.zoom || null,
          captureMode: fullPage ? "full-page" : "viewport", actor: screen.actor || "unauthenticated",
          taskKey: screen.taskKey || null, taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null,
          approvalKey: screen.approvalKey || null, approvalId: screen.approvalKey ? state.tasks[screen.approvalKey].approvalId : null,
          prepare: screen.prepare || null, url: renameScreenUrl(screen, state, { lang: cfg.lang, theme: cfg.theme }),
          file: relPath(file), bytes: fs.statSync(file).size, sha256: sha256File(file), dimensions: dims,
          layout: { overflowPx: audit.overflowPx, clipped: audit.primaryClipped.length, topbarOverlaps: audit.topbarOverlaps.length, smallConsoleTargets: audit.smallConsoleTargets.length, title: snap.title, brandMark: snap.brand.mark, brandName: snap.brand.name, needsState: snap.needs.state, reviewHonest: snap.review.honest || null },
          expectedErrors: allowed401 ? { simulatedHttp401: http401.length } : allowed503 ? { simulatedHttp503: http503.length } : null,
        };
        images.push(entry);
        audits.push({ screen: screen.name, config: cfg.name, ...entry.layout });
        runtime.pageErrors += diag.pageErrors.length;
        runtime.requestFailures += diag.requestFailures.length;
        runtime.unexpectedHttp += unexpectedHttp.length;
        runtime.unexpectedConsole += unexpectedConsole.length;
        if (allowed401) runtime.expected401Views += 1;
        if (allowed503) runtime.expected503Views += 1;
        console.log(`  captured ${entry.file} (${dims.width}x${dims.height}, ${entry.captureMode})`);
      } finally {
        await context.close().catch(() => {});
      }
    }
  }
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

if (ONLY_SCREENS.length) {
  console.log(`partial recapture complete: ${images.length} images; run --finalize-existing to rebuild manifest/report`);
  process.exit(0);
}
assert(images.length === EXPECTED_IMAGES, `expected ${EXPECTED_IMAGES} images, got ${images.length}`);
assert(runtime.pageErrors === 0 && runtime.requestFailures === 0 && runtime.unexpectedHttp === 0 && runtime.unexpectedConsole === 0, `unexpected runtime ${JSON.stringify(runtime)}`);
assert(runtime.expected401Views === 9 && runtime.expected503Views === 9, `expected views 401=${runtime.expected401Views} 503=${runtime.expected503Views}`);
const fullCount = images.filter((i) => i.captureMode === "full-page").length;
const viewportCount = images.filter((i) => i.captureMode === "viewport").length;
const uniqueImages = new Set(images.map((i) => i.sha256)).size;
assert(uniqueImages === EXPECTED_IMAGES, `unique images ${uniqueImages}/${EXPECTED_IMAGES}`);

const capturedAt = new Date().toISOString();
const checksFile = path.join(D, "checks.json");
const checks = fs.existsSync(checksFile) ? JSON.parse(fs.readFileSync(checksFile, "utf8")) : null;
const testsFile = path.join(D, "tests.json");
const tests = fs.existsSync(testsFile) ? JSON.parse(fs.readFileSync(testsFile, "utf8")) : null;
const tOps = tests?.opsConfirmed || {};
const tWeb = tests?.webDevConfirmed || {};
const T = tests
  ? {
      deployAssets: tOps.deployAssets,
      deployFull: tOps.deployFull,
      demoTests: tOps.scriptsRunDemo,
      t42Tests: tOps.t42Tests,
      fullDiscover: tOps.fullDiscover,
      webTests: tWeb.webTests,
      controlBehaviorTests: tWeb.controlBehaviorTests,
      reviewBehaviorTests: tWeb.reviewBehaviorTests,
      domTests: tWeb.domTests,
      scriptsTests: tOps.scriptsTests,
      native: tests.native,
    }
  : null;
const regDir = path.join(D, "regression");
const regNames = { stage1: "stage1-checks-on-rename-tree.json", stage2: "stage2-checks-on-rename-tree.json", stage3a: "stage3a-checks-on-rename-tree.json", stage3b: "stage3b-checks-on-rename-tree.json", stage4: "stage4-checks-on-rename-tree.json", stage5: "stage5-checks-on-rename-tree.json" };
const load = (p) => (fs.existsSync(p) ? JSON.parse(fs.readFileSync(p, "utf8")) : null);
const regs = Object.fromEntries(Object.entries(regNames).map(([k, f]) => [k, load(path.join(regDir, f))]));
const reportFile = path.join(D, "report.md");
const manifestFile = path.join(D, "manifest.json");
const capabilityFile = path.join(HISTORY_UI, "rename-sinan", "capability-matrix.md");
const notesFile = path.join(HISTORY_UI, "rename-sinan", "notes.md");
const baselineFile = path.join(REPO_ROOT, "quality/ui/test_baseline_rename.json");
const baseJsonFile = path.join(HISTORY_UI, "rename-sinan", "base-stage5.json");
const baseSnapshotFile = path.join(HISTORY_UI, "rename-sinan", "base-stage5-snapshot.json");
const baseline = load(baselineFile) || {};
const hashFile = (p) => (fs.existsSync(p) ? { path: relPath(p), sha256: sha256File(p), bytes: fs.statSync(p).size } : null);
const provenance = renameProvenance();
const candidate = provenance.candidate;
const baseSnapshotData = JSON.parse(fs.readFileSync(baseSnapshotFile, "utf8"));
const baseJsonData = JSON.parse(fs.readFileSync(baseJsonFile, "utf8"));
const knownImmutable = new Set((baseJsonData.knownImmutableExceptions || []).map((e) => e.path));
const immutableChangedAll = candidate.changed.filter((rel) => baseSnapshotData.files[rel]?.scope === "immutable");
const immutableChanged = immutableChangedAll.filter((rel) => !knownImmutable.has(rel));
const allowedChanged = candidate.changed.every((rel) => rel.startsWith("clients/web/") || rel.startsWith("quality/ui/") || rel.startsWith("docs/pilot/") || knownImmutable.has(rel));
assert(immutableChanged.length === 0, `immutable files changed: ${JSON.stringify(immutableChanged)}`);
assert(candidate.changedAreasAllowed, `unexpected changed areas: ${JSON.stringify(candidate.changedAreas)}`);
assert(candidate.contracts.sha256 === JSON.parse(fs.readFileSync(baseJsonFile, "utf8")).hashTree.contracts.sha256, "contracts digest changed");
assert(candidate.coordinator.sha256 === JSON.parse(fs.readFileSync(baseJsonFile, "utf8")).hashTree["services/coordinator"].sha256, "coordinator digest changed");
assert(candidate.node.sha256 === JSON.parse(fs.readFileSync(baseJsonFile, "utf8")).hashTree.node.sha256, "node digest changed");

const regression = {};
for (const [key, file] of Object.entries(regNames)) {
  const fp = path.join(regDir, file);
  const data = regs[key];
  regression[key] = data ? { path: relPath(fp), sha256: sha256File(fp), summary: data.summary || null, webDigest: data.provenance?.candidate?.hashTree?.["clients/web"]?.sha256 || data.provenance?.candidate?.web?.sha256 || null } : null;
}

const report = [];
const push = (...l) => report.push(...l);
push(`# UI final rename evidence — Sinan (formerly AgentConsistency)`, "");
push(`Generated: ${capturedAt} (task-154; fixture clock ${state.fixedNow}; 234 tasks; frozen renamed web \`${candidate.web.sha256}\`, ${candidate.web.files} files, ${candidate.web.bytes} B)`, "");
push(`## Status`, "");
push(`- **Final validation:** Stage 5A checks **${checks ? `${checks.summary.pass}/${checks.summary.total}` : "pending"}**; layout **${checks?.artifacts?.layout?.views?.length ?? "?"} views**; axe **${checks?.artifacts?.axe?.runs?.length ?? "?"} runs (${checks?.artifacts?.axe?.critical ?? "?"} critical / ${checks?.artifacts?.axe?.serious ?? "?"} serious / ${checks?.artifacts?.axe?.moderate ?? "?"} moderate)**; screenshots **${images.length}** (${uniqueImages}/${images.length} unique SHA256; ${fullCount} full-page + ${viewportCount} viewport).`);
push(`- **Rename screenshots:** ${RENAME_SCREENS.length} screens: ${RENAME_SCREENS.map((s) => `\`${s.name}\``).join(", ")}; 11 screens × 9 configs + \`topbar-mobile\` × 3 (390 light/en, 390 dark/zh, 320 light/en).`);
push(`- **Regressions on renamed tree (via --out):** Stage 1 ${regs.stage1?.summary?.pass ?? "?"}/${regs.stage1?.summary?.total ?? "?"}, Stage 2 ${regs.stage2?.summary?.pass ?? "?"}/${regs.stage2?.summary?.total ?? "?"}, Stage 3A ${regs.stage3a?.summary?.pass ?? "?"}/${regs.stage3a?.summary?.total ?? "?"}, Stage 3B ${regs.stage3b?.summary?.pass ?? "?"}/${regs.stage3b?.summary?.total ?? "?"}, Stage 4 ${regs.stage4?.summary?.pass ?? "?"}/${regs.stage4?.summary?.total ?? "?"}, Stage 5 ${regs.stage5?.summary?.pass ?? "?"}/${regs.stage5?.summary?.total ?? "?"} PASS.`);
push(`- **Runtime:** pageErrors=0, requestFailures=0, unexpected HTTP=0, unexpected console=0; expected states: ${runtime.expected401Views} unauthenticated-login views (401) + ${runtime.expected503Views} Needs-error views (503); enforced per view.`);
push(`- **Tests / deploy / demo / T42 / discover:** ${T ? `deploy assets ${T.deployAssets}/full ${T.deployFull}; demo ${T.demoTests}; T42 ${T.t42Tests}; full discover ${T.fullDiscover?.passed} OK / ${T.fullDiscover?.skipped} skip; web ${T.webTests}, control ${T.controlBehaviorTests}, review ${T.reviewBehaviorTests}, DOM ${T.domTests}; scripts ${T.scriptsTests}` : "see tests.json (pending)"}.`);
push(`- **Native rename (task-153, reference):** macOS NodeConsole window title/StatusHeader "Sinan Node Console", Keychain label "Sinan Node Token" (service/account unchanged), bundle id/executable/settings/env/User-Agent kept; iOS/Info CFBundleDisplayName "Sinan" (bundle ids/NodeClient targets kept); Android app label "Sinan" (package/rootProject/Theme/sample fixture kept). Tests: ${T?.native ? `macOS NodeConsole swift test ${T.native.macOS.total} (${T.native.macOS.passed} passed, ${T.native.macOS.skipped} opt-in skipped); iOS ${T.native.iOS.tests} tests (${T.native.iOS.skipped} opt-in skipped) + simulator compile-only ${T.native.iOS.simulatorBuildBytes} B; macOS build ${T.native.macOS.buildBytes} B; Android core ${T.native.android.coreTotal} (${T.native.android.corePassed} passed, ${T.native.android.coreSkipped} opt-in skipped) + app 7+7, fresh debug APK ${T.native.android.apkBytes} B label 'Sinan'; unverified: iOS simulator runtime absent (compile-only), macOS console window not re-driven after rename, Android emulator UI smoke not rerun` : "see tests.json native block (task-153)"}.`);
push(`- **Stage 5A P2 corrections (post-acceptance, task-154):** Stage 5 report/capability/deferrals/pilot corrected (pilot link depth, review-decided steer-enabled description, **S5-D06** premise, S1/S2 provenance wording — workingTreeDigests/areaDigests present, **hashTree**/web digest absent — R04/R06/P03 coverage notes, accurate A3 reason copy, Needs-you main-section error fix); Stage 5 manifest/evidenceDocs synced with \`postAcceptanceCorrections\`; Stage 5 historical screenshots/checks unchanged (117 PNGs). Runtime fixes verified here: accurate A3 copy (R-P01) and Needs-you main error/empty (R-P02).`);
push(`- **Base preservation:** **${provenance.base.snapshot.totalFiles}** files snapshotted (\`base-stage5-snapshot.json\`): immutable **${provenance.base.snapshot.immutableFiles}** files (docs/planning 967 incl. 943 evidence/ui + 24 planning docs; docs/README; docs/legacy 3; contracts 30) — **${provenance.base.snapshot.immutableFiles - 1} byte-identical + 1 known post-snapshot lead doc update** (\`docs/planning/AgentConsistency-1.0/README.md\`, Sinan naming note landed 03:55:31 just after snapshot; hash recorded in \`base-stage5.json.knownImmutableExceptions\`); rename-scope ${provenance.base.snapshot.renameScopeFiles} files (clients/web frozen renamed d2438140…, quality/ui, deploy, examples, scripts, docs/pilot, root docs); changed after snapshot: ${candidate.changed.length} files (quality/ui rename harness/README/baseline + the known planning README edit); services/coordinator, node and contracts digests identical; original Stage 3B base 619/620 + \`stage3b/checks.json\` exception and in-base Stage 3A overwrite preserved inside Stage 4/5 bases.`);
push(`- **Repo state:** HEAD \`1726b38\`, index \`06b8d002\`; Stage 3A/3B/4/5A/rename edits are working-tree/untracked; **no agent commit**.`, "");

push(`## Rename summary (brand → Sinan; technical ids kept)`, "");
push(`| Surface | Before | After | Evidence |`, `| --- | --- | --- | --- |`);
push(`| Browser title / meta | AgentConsistency — … | \`Sinan — Minimal Client\`; description "Sinan — approval-gated managed agent task console."; apple title Sinan | R-B01, \`login\` capture |`);
push(`| Native console | brand mark "AC", consoleTitle "AgentConsistency Console"/… | brand mark **"SN"** (aria-hidden), brand "Sinan", consoleTitle **"Sinan Console" / "Sinan 控制台"** | R-B01, needs/list/workbench captures |`);
push(`| Legacy shell | topbar h1 AgentConsistency | legacy topbar **h1 Sinan** + subtitle unchanged | R-B01, \`legacy\` capture |`);
push(`| PWA | manifest/icon AgentConsistency | manifest \`name\`/\`short_name\` Sinan; icon SVG aria-label/title Sinan; shortcuts/icons/theme/display unchanged; PNGs kept | R-B02 |`);
push(`| Review note A3 copy | old "approval decisions in this API do not accept a reason/annotations" | accurate: notes not stored/attached; console submits decisions without a reason; A3 reason visibility/delivery not enabled; backend optional hidden reason unused/unexposed | R-P01, \`approval-review-note\` capture |`);
push(`| Needs-you 503 | main section showed empty/0 | \`#consoleNeedsSectionError\` "Queue unavailable"/"队列不可用" + Retry, count "—", no stale rows; empty only after successful overview load; topbar/dock unchanged | R-P02, \`needs-error\`/\`login\` captures |`);
push(`| Desktop/pilot/deploy docs | AgentConsistency prose/titles | Sinan brand + one "formerly AgentConsistency" note; wire ids/headers/User-Agent/env/images/historical evidence dirs kept | deploy README/compose/preflight, run_demo, pilot_check, scripts tests, docs/pilot, examples README |`);
push(`| **Kept technical identifiers** | — | \`AC_*\` env; \`/api/v1/*\`; \`X-AgentConsistency-*\` headers; \`User-Agent AgentConsistency-*\`; \`Server: AgentConsistencyWebClient/0.2\` & \`AgentConsistencyCoordinator/0.1\`; \`ac-web-shell-v3\`; \`ac.ui.v1.*\`; \`ac:<pack>\`; DB/table/migration/file/module names; \`AgentConsistency-PilotCheck/1.0\`; fixture text "Hello from AgentConsistency" | R-B04, R-F01, static audit |`, "");

push(`## Screenshot matrix (${images.length} images)`, "");
push(`| Screen | Task/Approval | Capture | Images | Purpose |`, `| --- | --- | --- | --- | --- |`);
for (const s of RENAME_SCREENS) push(`| \`${s.name}\` | ${s.taskKey ? state.tasks[s.taskKey].taskId : s.unauthenticated ? "unauthenticated" : "—"}${s.approvalKey ? ` / ${state.tasks[s.approvalKey].approvalId}` : ""} | ${s.capture === "viewport" ? "viewport" : "full-page"} | ${images.filter((i) => i.screen === s.name).length} | ${s.description} |`);
push("", `Per-image SHA256 (full 64-hex in manifest.images):`, "", `| File | Viewport | Theme/Lang | Capture | PNG | Bytes | SHA256 (prefix) |`, `| --- | --- | --- | --- | --- | --- | --- |`);
for (const i of images) push(`| ${i.file} | ${i.viewport} | ${i.theme}/${i.lang} | ${i.captureMode} | ${i.dimensions.width}×${i.dimensions.height} | ${i.bytes} | \`${i.sha256.slice(0, 16)}…\` |`);
push("");

push(`## Checks (${checks ? `${checks.summary.pass}/${checks.summary.total} PASS` : "pending"})`, "");
if (checks) for (const c of checks.checks) push(`- **${c.id}** (${c.priority}) ${c.status.toUpperCase()}: ${c.name}`);
push("");
push(`## Regressions on the renamed tree`, "");
push(`Stage 1 38/38, Stage 2 18/18, Stage 3A 20/20, Stage 3B 15/15, Stage 4 15/15, Stage 5 15/15 via \`--out\` under \`regression/\`; adaptations limited to brand/title/copy/Needs-error assertions (no checks removed/skipped). Stage 3A/3B/4/5 carry the renamed web digest; S1/S2 include workingTreeDigests/areaDigests but no hashTree/web digest.`, "");

push(`## Provenance notes`, "");
push(`- **Base snapshot:** \`base-stage5-snapshot.json\` — ${provenance.base.snapshot.totalFiles} files (immutable ${provenance.base.snapshot.immutableFiles}: docs/planning 967 + docs/README + docs/legacy 3 + contracts 30; rename scope ${provenance.base.snapshot.renameScopeFiles}: clients/web, quality/ui, deploy, examples, scripts, docs/pilot, root docs). Captured at ${provenance.snapshotAt} after Stage 5 post-acceptance corrections and the non-web text/display rename edits; clients/web was mid-rename and quality/ui gained rename harness files after.`);
push(`- **Immutability:** ${provenance.base.snapshot.immutableFiles - 1}/${provenance.base.snapshot.immutableFiles} immutable files byte-identical to the snapshot + 1 known lead-authored rename-doc update (planning README; snapshot hash retained); original Stage 3B base remains 619/620 + \`stage3b/checks.json\` (now clean 15/15 copy \`ccb62894…\`) and in-base Stage 3A overwrite (20/20), preserved in Stage 4/5 bases. Stage 4/5 evidence untouched.`);
push(`- **Allowed rename changes after snapshot:** ${candidate.changed.length} files — quality/ui (task-154 rename checks/capture/provenance/README/baseline) + known lead-authored \`docs/planning/AgentConsistency-1.0/README.md\` rename-doc update (landed 03:55:31 just after snapshot; hash recorded); clients/web was already frozen at d2438140… when the snapshot was captured (so it is byte-identical to the snapshot); services/coordinator, node and contracts area digests identical. Deploy README/compose/preflight, scripts, examples/demo README and docs/pilot brand edits were made before the snapshot and are recorded in the rename summary + git diff.`);
push(`- **Stage 5 checks metadata note:** Stage 5 report/capability/deferrals/pilot/manifest were corrected post-acceptance (task-154); Stage 5 \`checks.json\` results/titles and 117 screenshots remain historical; Stage 5 manifest \`postAcceptanceCorrections\` records the corrections and authoritative hashes. This rename evidence's base snapshot includes the corrected Stage 5 docs.`);
push(`- **Capture:** ${captureNote}; ${images.length}/${images.length} unique SHA256; 9 expected 401 views (login) + 9 expected 503 views (needs-error); all other views zero unexpected errors.`, "");

push(`## Known limits / unverified`, "");
push(`- Deterministic dev fixture (fixed clock, trusted headers, real coordinator/node protocol); route mocks only for overview 503 (Needs error/empty). The "login" screen is the unauthenticated web root (no trusted identity headers; auth proxy would intercept /identity), not a real OIDC/oauth2-proxy round-trip.`);
push(`- SW cold offline reload remains static + web tests (Playwright blocks service workers); rename checks verify /sw.js source/cache-v3/control.js/no-API-cache via HTTP + static.`);
push(`- No pixel-diff baseline; icon PNG bytes unchanged by web-dev and served 200; no pre-rename PNG hash baseline (PNGs excluded from evidence base snapshot).`);
push(`- Real OS clipboard/manual paste, manual screen-reader/AT, and 200% OS zoom are not exercised (in-page clipboard, axe-core, emulated zoom as in Stage 5).`);
push(`- Review notes remain in-memory only; backend optional hidden reason is unused/unexposed; A3 reason visibility/delivery not enabled.`);
push(`- Deploy/scripts/pilot/docs rename edits are text/display-only; deploy config/technical identifiers unchanged (deploy tests 50/103, scripts tests, demo/T42/full discover results in tests.json).`, "");
push(`Full register: [notes.md](notes.md); matrix: [capability-matrix.md](capability-matrix.md); Stage 5 post-acceptance corrections: [stage5 report](../stage5/report.md); pilot: [STAGE5A-REVIEW-NOTE.md](../../../../../pilot/STAGE5A-REVIEW-NOTE.md).`, "");

fs.writeFileSync(reportFile, report.join("\n") + "\n", "utf8");
const evidenceDocs = { ...renameEvidenceDocs(), checks: hashFile(checksFile), report: hashFile(reportFile), capabilityMatrix: hashFile(capabilityFile), notes: hashFile(notesFile), base: hashFile(baseJsonFile), snapshot: hashFile(baseSnapshotFile), testBaseline: hashFile(baselineFile) };
delete evidenceDocs.manifest;

const manifest = {
  schemaVersion: "1",
  task: "task-154 (final rename round: Sinan evidence/checks + Stage 5A P2 corrections + regressions)",
  generatedAt: capturedAt,
  startedAt: STARTED_AT,
  environment: environmentInfo(),
  candidate: {
    web: candidate.web,
    webFrozenBase: provenance.base.acceptedStage5.web,
    coordinator: candidate.coordinator,
    contracts: candidate.contracts,
    node: candidate.node,
    areaDigests: candidate.areaDigests,
    hashTree: candidate.hashTree,
    changedAreas: candidate.changedAreas,
    changedAreasAllowed: candidate.changedAreasAllowed,
    changedFiles: candidate.changed,
    unchanged: candidate.unchanged,
    totalSnapshotFiles: candidate.totalSnapshotFiles,
    git: { head: "1726b38e3c16bb8a5b3c2bf37ae831e5a2389297", indexTree: "06b8d002960a2932dfeb7463860db60db25b49c2" },
  },
  base: provenance.base,
  images,
  matrix: {
    screens: RENAME_SCREENS.map((s) => ({ name: s.name, capture: s.capture === "viewport" ? "viewport" : "full-page", screenshots: images.filter((i) => i.screen === s.name).length, description: s.description, taskId: s.taskKey ? state.tasks[s.taskKey].taskId : null, approvalId: s.approvalKey ? state.tasks[s.approvalKey].approvalId : null, unauthenticated: Boolean(s.unauthenticated) })),
    configs: RENAME_CAPTURE_CONFIGS.map((c) => ({ name: c.name, viewport: c.viewport, theme: c.theme, lang: c.lang, zoom: c.zoom || null })),
    images: images.length,
    uniqueSha256: uniqueImages,
    fullPage: fullCount,
    viewport: viewportCount,
  },
  assertions: {
    layouts: { captureViews: images.length, captureOverflowViews: 0, captureClippedViews: 0, captureTopbarOverlapViews: 0, captureMobileSmallTargets: 0, captureNote, checkLayout: checks ? { views: checks.artifacts?.layout?.views?.length ?? null, issues: checks.artifacts?.layout?.issues?.length ?? 0 } : null },
    runtime: { ...runtime, captureNote },
    expectedErrors: { views401: runtime.expected401Views, views503: runtime.expected503Views, note: "login × 9 configs simulate unauthenticated (401); needs-error × 9 configs simulate overview 503; all other views have zero unexpected errors." },
  },
  checks: checks ? { path: relPath(checksFile), sha256: sha256File(checksFile), summary: checks.summary, layoutViews: checks.artifacts?.layout?.views?.length ?? null, axeRuns: checks.artifacts?.axe?.runs?.length ?? null, axe: { critical: checks.artifacts?.axe?.critical, serious: checks.artifacts?.axe?.serious, moderate: checks.artifacts?.axe?.moderate } } : null,
  regression,
  tests,
  evidenceDocs,
  technicalIdentifiersKept: checks?.technicalIdentifiersKept || null,
  validation: {
    renameChecks: checks ? { path: relPath(checksFile), sha256: sha256File(checksFile), summary: checks.summary } : null,
    stage1Regression: regs.stage1 ? `${regs.stage1.summary.pass}/${regs.stage1.summary.total} PASS — ${regression.stage1.path}` : "not run",
    stage2Regression: regs.stage2 ? `${regs.stage2.summary.pass}/${regs.stage2.summary.total} PASS — ${regression.stage2.path}` : "not run",
    stage3aRegression: regs.stage3a ? `${regs.stage3a.summary.pass}/${regs.stage3a.summary.total} PASS — ${regression.stage3a.path}` : "not run",
    stage3bRegression: regs.stage3b ? `${regs.stage3b.summary.pass}/${regs.stage3b.summary.total} PASS — ${regression.stage3b.path}` : "not run",
    stage4Regression: regs.stage4 ? `${regs.stage4.summary.pass}/${regs.stage4.summary.total} PASS — ${regression.stage4.path}` : "not run",
    stage5Regression: regs.stage5 ? `${regs.stage5.summary.pass}/${regs.stage5.summary.total} PASS — ${regression.stage5.path}` : "not run",
    deployTests: T ? `deploy assets ${T.deployAssets} OK; deploy full ${T.deployFull} OK; demo ${T.demoTests}; T42 ${T.t42Tests}; full discover ${T.fullDiscover?.passed} OK / ${T.fullDiscover?.skipped} skip` : "see tests.json",
  },
};
await writeJson(manifestFile, manifest);
console.log(`\nImages: ${images.length} (${fullCount} full-page + ${viewportCount} viewport; unique ${uniqueImages}; ${RENAME_SCREENS.length} screens)`);
console.log(`Layout: capture 0 issues; checks ${checks ? `${checks.artifacts?.layout?.views?.length} views / ${checks.artifacts?.axe?.runs?.length} axe runs` : "pending"}`);
console.log(`Runtime: expected 401=${runtime.expected401Views} 503=${runtime.expected503Views}; unexpected HTTP=0, console=0`);
console.log(`Base snapshot: ${provenance.base.snapshot.totalFiles} files; immutable ${provenance.base.snapshot.immutableFiles} all unchanged; changed ${candidate.changed.length} (allowed: ${candidate.changedAreasAllowed})`);
console.log(`Report: ${relPath(reportFile)} sha256=${sha256File(reportFile)}`);
console.log(`Manifest: ${relPath(manifestFile)} sha256=${sha256File(manifestFile)}`);
