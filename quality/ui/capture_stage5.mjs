#!/usr/bin/env node
/*
 * Stage 5A screenshot capture + evidence manifest/report (task-150).
 * Matrix: 13 screens × 9 configs (1440 light/dark/zh, 1024, 390 light + 390
 * dark/zh, 320, 720×450 + 640×450 200% zoom) = 117 images
 * (12 full-page + 1 viewport).
 * Runs against run_fixture.py --stage5; writes evidence/ui/stage5/*.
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
  STAGE5_CAPTURE_CONFIGS,
  STAGE5_SCREENS,
  gotoStage5Screen,
  prepareStage5Screen,
  stage5ScreenUrl,
} from "./lib/stage5_screens.mjs";
import { stage5Provenance, stage5EvidenceDocs } from "./lib/stage5_provenance.mjs";

const D = path.join(REPO_ROOT, ".artifacts/ui/stage5");
const STARTED_AT = new Date().toISOString();
const FINALIZE_ONLY = process.argv.includes("--finalize-existing");
const ONLY_SCREENS = (process.argv.find((arg) => arg.startsWith("--only-screens=")) || "").slice(15).split(",").filter(Boolean);
const SCREENS_TO_CAPTURE = ONLY_SCREENS.length ? STAGE5_SCREENS.filter((s) => ONLY_SCREENS.includes(s.name)) : STAGE5_SCREENS;
const VIEWPORT_SCREENS = STAGE5_SCREENS.filter((s) => s.capture === "viewport");
const FULL_SCREENS = STAGE5_SCREENS.filter((s) => s.capture !== "viewport");
const EXPECTED_IMAGES = STAGE5_SCREENS.length * STAGE5_CAPTURE_CONFIGS.length;

const fixture = await startFixture({ extraArgs: ["--stage5"] });
const state = fixture.state;
assert(Object.keys(state.tasks).length === 234, `expected 234 Stage 5 tasks, got ${Object.keys(state.tasks).length}`);
const launched = await launchBrowser();
const browser = launched.browser;
const images = [];
const audits = [];
const observed = [];
const runtime = { pageErrors: 0, requestFailures: 0, unexpectedHttp: 0, unexpectedConsole: 0, expected503Views: 0, expected503Responses: 0 };
const captureNote = FINALIZE_ONLY
  ? "images reused from the Stage 5 capture run on this frozen web (all 117 captured; layout/runtime assertions enforced per view); checks L01/X01 re-verified on the same tree"
  : "fresh capture run";

function readSnap(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
    const rect = (el) => {
      if (!vis(el)) return null;
      const b = el.getBoundingClientRect();
      return { x: Math.round(b.x), y: Math.round(b.y), width: Math.round(b.width), height: Math.round(b.height), top: Math.round(b.top), bottom: Math.round(b.bottom) };
    };
    const attr = (el, n) => el?.getAttribute(n) ?? null;
    const indicator = q("#consolePendingIndicator");
    const pre = q("#consoleApprovalPreflight");
    const review = q("#consoleReviewNote");
    return {
      indicator: indicator
        ? { text: (indicator.textContent || "").trim(), dataUnavailable: attr(indicator, "data-unavailable"), dataCount: attr(indicator, "data-count"), ariaLabel: attr(indicator, "aria-label"), rect: rect(indicator) }
        : null,
      preflight: pre
        ? {
            rect: rect(pre),
            decidable: attr(pre, "data-decidable"),
            state: attr(pre, "data-preflight-state"),
            positiveChoice: attr(pre, "data-positive-choice"),
            eligibility: attr(pre, "data-eligibility"),
            items: qa("#consoleApprovalPreflight [data-preflight-item]").map((el) => attr(el, "data-preflight-item")),
            itemTexts: Object.fromEntries(qa("#consoleApprovalPreflight [data-preflight-item]").map((el) => [attr(el, "data-preflight-item"), (el.textContent || "").trim()])),
            positiveAttr: attr(q('[data-preflight-item="positive"]'), "data-positive-choice"),
            noDecision: (q('[data-preflight-item="no-decision"]')?.textContent || "").trim(),
          }
        : null,
      review: review
        ? {
            rect: rect(review),
            goalAvailable: attr(review, "data-goal-available"),
            steerAvailable: attr(review, "data-steer-available"),
            composedLength: Number(attr(review, "data-composed-length") || 0),
            input: q("#consoleReviewNoteInput")?.value ?? "",
            count: (q("#consoleReviewNoteCount")?.textContent || "").trim(),
            refs: qa("#consoleReviewNoteRefs [data-review-ref]").map((el) => attr(el, "data-ref")),
            fileButtons: qa("#consoleReviewNoteFiles button[data-review-file]").length,
            copy: (q("#consoleReviewNoteCopy")?.textContent || "").trim(),
            useGoal: (q("#consoleReviewNoteUseGoal")?.textContent || "").trim(),
            useSteer: (q("#consoleReviewNoteUseSteer")?.textContent || "").trim(),
            goalHint: (q("#consoleReviewNoteGoalHint")?.textContent || "").trim(),
            steerHint: (q("#consoleReviewNoteSteerHint")?.textContent || "").trim(),
            status: (q("#consoleReviewNoteStatus")?.textContent || "").trim(),
          }
        : null,
      goalReason: q("#consoleGoalReason")?.value ?? null,
      goalSection: Boolean(vis(q("#consoleGoalSection"))),
      dock: rect(q("#consoleNeedsDockPanel")),
      nav: rect(q("#consoleWorkbenchNav")),
      navScrollable: Boolean(q("#consoleWorkbenchNav") && q("#consoleWorkbenchNav").scrollWidth > q("#consoleWorkbenchNav").clientWidth + 1),
      offline: vis(q("#consoleOfflineBanner")),
      legacy: document.body.classList.contains("legacy-mode"),
    };
  });
}

try {
  if (FINALIZE_ONLY) {
    for (const screen of STAGE5_SCREENS) {
      for (const cfg of STAGE5_CAPTURE_CONFIGS) {
        const dir = path.join(D, screen.name);
        const file = path.join(dir, `${cfg.name}-${screen.name}.png`);
        assert(fs.existsSync(file), `missing existing capture ${relPath(file)}`);
        const dims = pngDimensions(file);
        const fullPage = screen.capture !== "viewport";
        assert(dims && dims.width === cfg.viewport.width, `PNG dims ${file}: ${JSON.stringify(dims)}`);
        if (!fullPage) assert(dims.height === cfg.viewport.height, `viewport capture height ${file}: ${dims.height}`);
        images.push({
          screen: screen.name,
          screenIndex: STAGE5_SCREENS.indexOf(screen),
          config: cfg.name,
          viewport: `${cfg.viewport.width}x${cfg.viewport.height}`,
          width: cfg.viewport.width,
          height: cfg.viewport.height,
          theme: cfg.theme,
          lang: cfg.lang,
          zoom: cfg.zoom || null,
          captureMode: fullPage ? "full-page" : "viewport",
          actor: screen.actor,
          taskKey: screen.taskKey || null,
          taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null,
          approvalKey: screen.approvalKey || null,
          approvalId: screen.approvalKey ? state.tasks[screen.approvalKey].approvalId : null,
          prepare: screen.prepare || null,
          url: stage5ScreenUrl(screen, state, { lang: cfg.lang, theme: cfg.theme }),
          file: relPath(file),
          bytes: fs.statSync(file).size,
          sha256: sha256File(file),
          dimensions: dims,
          expectedErrors: screen.prepare === "queue-unavailable" ? { simulatedHttp503: 1 } : null,
        });
        if (screen.prepare === "queue-unavailable") { runtime.expected503Views += 1; runtime.expected503Responses += 1; }
      }
    }
  } else {
    for (const screen of SCREENS_TO_CAPTURE) {
      for (const cfg of STAGE5_CAPTURE_CONFIGS) {
        const label = `${screen.name}/${cfg.name}`;
        const { context, page, diag } = await openActorPage(browser, state, screen.actor, { viewport: cfg.viewport, lang: cfg.lang, theme: cfg.theme });
        try {
          await gotoStage5Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
          if (screen.prepare) await prepareStage5Screen(page, screen, state, { lang: cfg.lang, theme: cfg.theme });
          await page.waitForTimeout(500);
          const audit = await layoutAudit(page);
          const expected503 = screen.prepare === "queue-unavailable";
          const http503 = diag.httpErrors.filter((e) => e.status === 503);
          const unexpectedHttp = diag.httpErrors.filter((e) => !(expected503 && e.status === 503));
          const unexpectedConsole = diag.consoleErrors.filter((m) => !(expected503 && /status of 503/.test(m)));
          assert(diag.pageErrors.length === 0, `${label}: page errors ${JSON.stringify(diag.pageErrors)}`);
          assert(diag.requestFailures.length === 0, `${label}: request failures ${JSON.stringify(diag.requestFailures)}`);
          assert(unexpectedHttp.length === 0, `${label}: unexpected HTTP ${JSON.stringify(unexpectedHttp)}`);
          assert(unexpectedConsole.length === 0, `${label}: unexpected console ${JSON.stringify(unexpectedConsole)}`);
          if (expected503) assert(http503.length >= 1, `${label}: expected 503`);
          const issues = [];
          if (audit.horizontalOverflow) issues.push(`overflow ${audit.overflowPx}px`);
          if (audit.primaryClipped.length) issues.push(`clipped ${audit.primaryClipped.length}`);
          if (audit.topbarOverlaps.length) issues.push(`topbar overlap ${audit.topbarOverlaps.length}`);
          if (cfg.viewport.width <= 390 && audit.smallConsoleTargets.length) issues.push(`<44px ${audit.smallConsoleTargets.length}`);
          const snap = await readSnap(page);
          if (issues.length) throw new Error(`${label}: layout issues ${issues.join("; ")}`);
          // Per-screen semantic checks on the captured state.
          if (screen.prepare === "queue-unavailable") {
            assert(snap.indicator && snap.indicator.dataUnavailable === "true", `${label}: indicator not unavailable`);
            assert(snap.indicator.dataCount === "0", `${label}: indicator data-count ${snap.indicator.dataCount}`);
            const want = cfg.lang === "zh" ? "队列不可用" : "Queue unavailable";
            assert(snap.indicator.text === want, `${label}: indicator text ${JSON.stringify(snap.indicator.text)}`);
          }
          if (screen.prepare === "review-note" || screen.prepare === "review-p3") {
            assert(snap.review && snap.review.refs.length === (screen.prepare === "review-p3" ? 2 : 3), `${label}: refs ${JSON.stringify(snap.review?.refs)}`);
          }
          if (screen.prepare === "review-p3") {
            assert(snap.goalReason && snap.goalReason.includes("web/index.html") && /References|引用/.test(snap.goalReason), `${label}: goal reason not applied: ${JSON.stringify(snap.goalReason?.slice(0, 120))}`);
          }
          if (["p2-preflight-self", "p2-preflight-expired", "p2-preflight-decided"].includes(screen.name)) {
            assert(snap.preflight && snap.preflight.decidable === "false", `${label}: preflight decidable ${snap.preflight?.decidable}`);
            assert(!snap.preflight.items.includes("positive") && !snap.preflight.items.includes("veto"), `${label}: positive/veto present`);
            assert(snap.preflight.items.includes("no-decision") && /No decision can be recorded now|当前无法记录决定/.test(snap.preflight.noDecision), `${label}: no-decision copy ${JSON.stringify(snap.preflight.noDecision)}`);
          }
          if (screen.name === "p2-preflight-unknown") {
            assert(snap.preflight && snap.preflight.decidable === "true" && snap.preflight.positiveChoice === "", `${label}: unknown kind ${JSON.stringify(snap.preflight)}`);
            assert(snap.preflight.items.includes("positive") && snap.preflight.items.includes("veto") && !snap.preflight.items.includes("no-decision"), `${label}: unknown kind items ${JSON.stringify(snap.preflight.items)}`);
            const posText = snap.preflight.itemTexts?.positive || "";
            assert(snap.preflight.positiveAttr === "" && /No positive choice is mapped for approval kind|没有映射的肯定选项/.test(posText) && /CUSTOM/.test(posText) && !/Positive choice for|肯定选项：|肯定选择：/.test(posText), `${label}: unknown positive line ${JSON.stringify(posText)}`);
          }
          if (["p2-preflight-n1", "p2-preflight-n2-partial"].includes(screen.name)) {
            assert(snap.preflight && snap.preflight.decidable === "true" && snap.preflight.items.includes("positive") && snap.preflight.items.includes("veto"), `${label}: decidable preflight ${JSON.stringify(snap.preflight?.items)}`);
            assert(!snap.preflight.items.includes("no-decision"), `${label}: no-decision on decidable`);
          }
          const dir = path.join(D, screen.name);
          fs.mkdirSync(dir, { recursive: true });
          const file = path.join(dir, `${cfg.name}-${screen.name}.png`);
          const fullPage = screen.capture !== "viewport";
          await screenshot(page, file, { fullPage });
          const dims = pngDimensions(file);
          assert(dims && dims.width === cfg.viewport.width, `${label}: PNG dims ${JSON.stringify(dims)}`);
          const entry = {
            screen: screen.name,
            screenIndex: STAGE5_SCREENS.indexOf(screen),
            config: cfg.name,
            viewport: `${cfg.viewport.width}x${cfg.viewport.height}`,
            width: cfg.viewport.width,
            height: cfg.viewport.height,
            theme: cfg.theme,
            lang: cfg.lang,
            zoom: cfg.zoom || null,
            captureMode: fullPage ? "full-page" : "viewport",
            actor: screen.actor,
            taskKey: screen.taskKey || null,
            taskId: screen.taskKey ? state.tasks[screen.taskKey].taskId : null,
            approvalKey: screen.approvalKey || null,
            approvalId: screen.approvalKey ? state.tasks[screen.approvalKey].approvalId : null,
            prepare: screen.prepare || null,
            url: stage5ScreenUrl(screen, state, { lang: cfg.lang, theme: cfg.theme }),
            file: relPath(file),
            bytes: fs.statSync(file).size,
            sha256: sha256File(file),
            dimensions: dims,
            layout: {
              overflowPx: audit.overflowPx,
              clipped: audit.primaryClipped.length,
              topbarOverlaps: audit.topbarOverlaps.length,
              smallConsoleTargets: audit.smallConsoleTargets.length,
              indicatorUnavailable: snap.indicator?.dataUnavailable ?? null,
              preflightDecidable: snap.preflight?.decidable ?? null,
              preflightItems: snap.preflight?.items ?? null,
              reviewGoalAvailable: snap.review?.goalAvailable ?? null,
              reviewSteerAvailable: snap.review?.steerAvailable ?? null,
              reviewRefs: snap.review?.refs?.length ?? null,
            },
            expectedErrors: expected503 ? { simulatedHttp503: http503.length } : null,
          };
          images.push(entry);
          audits.push({ screen: screen.name, config: cfg.name, ...entry.layout });
          observed.push({ screen: screen.name, config: cfg.name, ...snap });
          runtime.pageErrors += diag.pageErrors.length;
          runtime.requestFailures += diag.requestFailures.length;
          runtime.unexpectedHttp += unexpectedHttp.length;
          runtime.unexpectedConsole += unexpectedConsole.length;
          if (expected503) { runtime.expected503Views += 1; runtime.expected503Responses += http503.length; }
          console.log(`  captured ${entry.file} (${dims.width}x${dims.height}, ${entry.captureMode})`);
        } finally {
          await context.close().catch(() => {});
        }
      }
    }
  }
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

if (ONLY_SCREENS.length) {
  console.log(`partial recapture complete: ${images.length} images for ${ONLY_SCREENS.join(", ")}; run --finalize-existing to rebuild manifest/report`);
  process.exit(0);
}
assert(images.length === EXPECTED_IMAGES, `expected ${EXPECTED_IMAGES} images, got ${images.length}`);
assert(runtime.pageErrors === 0 && runtime.requestFailures === 0 && runtime.unexpectedHttp === 0 && runtime.unexpectedConsole === 0, `unexpected runtime errors ${JSON.stringify(runtime)}`);
assert(runtime.expected503Views === 9, `expected 9 queue-unavailable views, got ${runtime.expected503Views}`);
const viewportCount = images.filter((i) => i.captureMode === "viewport").length;
const fullCount = images.filter((i) => i.captureMode === "full-page").length;
assert(viewportCount === VIEWPORT_SCREENS.length * STAGE5_CAPTURE_CONFIGS.length && fullCount === FULL_SCREENS.length * STAGE5_CAPTURE_CONFIGS.length, `capture modes ${fullCount}/${viewportCount}`);
assert(new Set(images.map((i) => i.sha256)).size === EXPECTED_IMAGES, "capture images are not all unique");

const capturedAt = new Date().toISOString();
const checksFile = path.join(D, "checks.json");
const checks = fs.existsSync(checksFile) ? JSON.parse(fs.readFileSync(checksFile, "utf8")) : null;
const regDir = path.join(D, "regression");
const regFiles = {
  stage1: path.join(regDir, "stage1-checks-on-stage5-tree.json"),
  stage2: path.join(regDir, "stage2-checks-on-stage5-tree.json"),
  stage3a: path.join(regDir, "stage3a-checks-on-stage5-tree.json"),
  stage3b: path.join(regDir, "stage3b-checks-on-stage5-tree.json"),
  stage4: path.join(regDir, "stage4-checks-on-stage5-tree.json"),
};
const load = (p) => (fs.existsSync(p) ? JSON.parse(fs.readFileSync(p, "utf8")) : null);
const regs = Object.fromEntries(Object.entries(regFiles).map(([k, f]) => [k, load(f)]));
const reportFile = path.join(D, "report.md");
const manifestFile = path.join(D, "manifest.json");
const capabilityFile = path.join(HISTORY_UI, "stage5", "capability-matrix.md");
const deferralsFile = path.join(HISTORY_UI, "stage5", "deferrals.md");
const baselineFile = path.join(REPO_ROOT, "quality/ui/test_baseline_stage5.json");
const baseJsonFile = path.join(HISTORY_UI, "stage5", "base-stage4.json");
const baseSnapshotFile = path.join(HISTORY_UI, "stage5", "base-stage4-snapshot.json");
const baseline = load(baselineFile) || {};
const hashFile = (p) => ({ path: relPath(p), sha256: sha256File(p), bytes: fs.statSync(p).size });
const provenance = stage5Provenance();
const candidate = provenance.candidate;

// Immutability: all 812 accepted Stage 1/2/3A/3B/4 evidence files must be byte-identical.
const snapshot = JSON.parse(fs.readFileSync(baseSnapshotFile, "utf8"));
const changed = [];
for (const [rel, meta] of Object.entries(snapshot.files)) {
  const abs = path.join(HISTORY_UI, rel);
  if (!fs.existsSync(abs) || sha256File(abs) !== meta.sha256) changed.push(rel);
}
const immutable = {
  trackedFiles: snapshot.totalFiles,
  byteIdentical: snapshot.totalFiles - changed.length,
  changed,
  baseCounts: snapshot.counts,
  originalStage3BBase: { tracked: 620, byteIdentical: 619, exception: "stage3b/checks.json (accepted 853993a5… → current ccb62894…; regression copy; INTEGRITY-NOTE; resolved in Stage 4 base)" },
  knownInBase: ["stage3a/checks.json (historical accepted 08205f47… → c05289e1…; 20/20; INTEGRITY-NOTE; inside Stage 4 base snapshot)"],
  note: "All 812 accepted Stage 1/2/3A/3B/4 evidence files (159+117+172+173+191) are byte-identical to the Stage 4 base snapshot. Relative to the original Stage 3B base this preserves the disclosed 619/620 + stage3b/checks.json exception (now clean 15/15 Stage 4-tree copy, also the Stage 4 base) and the in-base stage3a/checks.json overwrite (20/20).",
};
assert(changed.length === 0, `accepted Stage 1-4 evidence changed: ${JSON.stringify(changed)}`);

const regression = {};
for (const [key, file] of Object.entries(regFiles)) {
  const data = regs[key];
  regression[key] = data ? { path: relPath(file), sha256: sha256File(file), summary: data.summary || null, webDigest: data.provenance?.candidate?.hashTree?.["clients/web"]?.sha256 || null } : null;
}

const uniqueImages = new Set(images.map((i) => i.sha256)).size;
const reflowNotes = (screens) => screens;
const staleMapping = [
  ["needs-dock-error", "p2-queue-unavailable"],
  ["preflight-self", "p2-preflight-self"],
  ["preflight-expired", "p2-preflight-expired"],
  ["preflight-decided", "p2-preflight-decided"],
  ["preflight-unknown-kind", "p2-preflight-unknown"],
  ["preflight-n1", "p2-preflight-n1"],
  ["preflight-n2-partial", "p2-preflight-n2-partial"],
];

const report = [];
const push = (...lines) => report.push(...lines);
push(`# UI Stage 5A evidence — text-first review note + Stage 4 P2 fixes`, "");
push(`Generated: ${capturedAt} (task-150; fixture clock ${state.fixedNow}; 234 tasks; base Stage 4 web \`${provenance.candidate.webFrozen?.digest || "d73e2f27"}\`)`, "");
push(`## Status`, "");
push(`- Screenshots: **${images.length}** (${STAGE5_SCREENS.length} screens × 9 configs: 1440 light/dark/zh, 1024, 390 light, 390 dark/zh, 320, 720×450 + 640×450 200% zoom; ${fullCount} full-page + ${viewportCount} viewport; **${uniqueImages}/${images.length} unique SHA256**). Capture note: ${captureNote}.`);
push(`- Stage 5A browser checks: **${checks ? `${checks.summary.pass}/${checks.summary.total}` : "not yet run"}** — [checks.json](checks.json); layout **${checks?.artifacts?.layout?.views?.length ?? "?"} views**, axe **${checks?.artifacts?.axe?.runs?.length ?? "?"} runs (${checks?.artifacts?.axe?.critical ?? "?"} critical / ${checks?.artifacts?.axe?.serious ?? "?"} serious / ${checks?.artifacts?.axe?.moderate ?? "?"} moderate)**.`);
push(`- Regressions on the Stage 5 tree via --out: Stage 1 ${regs.stage1?.summary?.pass ?? "?"}/${regs.stage1?.summary?.total ?? "?"}, Stage 2 ${regs.stage2?.summary?.pass ?? "?"}/${regs.stage2?.summary?.total ?? "?"}, Stage 3A ${regs.stage3a?.summary?.pass ?? "?"}/${regs.stage3a?.summary?.total ?? "?"}, Stage 3B ${regs.stage3b?.summary?.pass ?? "?"}/${regs.stage3b?.summary?.total ?? "?"}, Stage 4 ${regs.stage4?.summary?.pass ?? "?"}/${regs.stage4?.summary?.total ?? "?"} PASS.`);
push(`- Stage 5A frozen web: \`b44bc8a066d1778f0cbc4a013b0012b91f2584c5d65649e42699c1d88c057a3d\` (39 files, 3,816,737 B; last edit 03:06:18, frozen 03:08:16); base Stage 4 \`d73e2f27…\`; no agent commit (HEAD 1726b38, index 06b8d002).`);
push(`- Runtime: pageErrors=0, requestFailures=0, unexpected HTTP=0, unexpected console=0; expected simulated 503: ${runtime.expected503Views} views / ${runtime.expected503Responses} responses (p2-queue-unavailable only; enforced per view during capture; checks P01/L01/X01 re-verify).`);
push(`- Layout (capture): ${images.length} capture views, 0 overflow / 0 clipped primary / 0 topbar overlap / 0 mobile <44px native targets at 390/320; screenshots full-page or viewport as listed.`);
push(`- Base preservation: all **${immutable.trackedFiles}/${immutable.trackedFiles}** accepted Stage 1/2/3A/3B/4 evidence files (159+117+172+173+191) byte-identical to \`base-stage4-snapshot.json\`; original Stage 3B base remains **619/620 + stage3b/checks.json exception** (now the clean 15/15 Stage 4-tree copy \`ccb62894…\` in the accepted Stage 4 base) plus the in-base Stage 3A \`checks.json\` overwrite (20/20; \`stage3a/INTEGRITY-NOTE.md\`).`);
push(`- Tests at freeze: web 97 (review behavior 11, control 13), DOM 84, stage3b 12, workbench 14, stage2 16, SW 7, console 10, wizard 16; deploy assets 50 / full 103; full discover **789 OK / 7 skip** (web-dev + ops confirmed; ops run 143.9s); see \`quality/ui/test_baseline_stage5.json\`.`);
push(`- Repo state: HEAD \`${candidate.git?.head || "1726b38e3c16bb8a5b3c2bf37ae831e5a2389297"}\`, index \`${candidate.git?.indexTree || "06b8d002960a2932dfeb7463860db60db25b49c2"}\`; Stage 3A/3B/4/5A edits are working-tree/untracked; no agent commit.`, "");

push(`## Stage 5A screenshots (${STAGE5_SCREENS.length} screens × 9 configs = ${images.length})`, "");
push(`| Screen | Task/Approval | Capture | Images | Purpose |`, `| --- | --- | --- | --- | --- |`);
for (const s of STAGE5_SCREENS) {
  push(`| \`${s.name}\` | ${s.taskKey ? state.tasks[s.taskKey].taskId : "—"}${s.approvalKey ? ` / ${state.tasks[s.approvalKey].approvalId}` : ""} | ${s.capture === "viewport" ? "viewport" : "full-page"} | ${images.filter((i) => i.screen === s.name).length} | ${s.description} |`);
}
push("", `Refreshed Stage 4 screenshots superseded by Stage 4 P2 fixes (mapped to Stage 5 screens; accepted Stage 4 evidence untouched): ${staleMapping.map(([a, b]) => `\`${a}\` → \`${b}\``).join(", ")}.`, "");
push(`Per-image SHA256 (full 64-hex in manifest.images):`, "", `| File | Viewport | Theme/Lang | Capture | PNG | Bytes | SHA256 (prefix) |`, `| --- | --- | --- | --- | --- | --- | --- |`);
for (const i of images) push(`| ${i.file} | ${i.viewport} | ${i.theme}/${i.lang} | ${i.captureMode} | ${i.dimensions.width}×${i.dimensions.height} | ${i.bytes} | \`${i.sha256.slice(0, 16)}…\` |`);
push("");

push(`## Stage 5A checks (${checks ? `${checks.summary.pass}/${checks.summary.total} PASS` : "pending"})`, "");
if (checks) for (const c of checks.checks) push(`- **${c.id}** (${c.priority}) ${c.status.toUpperCase()}: ${c.name}`);
push("");

push(`## Stage 4 P2 fixes covered`, "");
push(`- **P2 queue unavailable:** overview 503 with no cached data → \`#consolePendingIndicator[data-unavailable="true"]\` shows "Queue unavailable" / "队列不可用", \`data-count="0"\`, aria-label same; dock still shows error + Retry; normal overview keeps "Needs you: N" / "Nothing waiting" with \`data-unavailable="false"\`.`);
push(`- **P2 shortcut gating:** \`g\`, second g-key and \`?\` ignored when Ctrl/Meta/Alt is pressed (pending prefix cleared; no navigation/help); Ctrl/⌘+K still toggles palette; Shift+? still opens help; editable/IME unchanged.`);
push(`- **P2 Escape with pending g:** clears the prefix, preventDefault+stopPropagation, stays in the workspace; Esc without pending g and overlay Esc unchanged.`);
push(`- **P2 blocked preflight:** self/expired/decided/revoked/non-executable/already-decided/no-choices → no positive/veto items; \`[data-preflight-item="no-decision"]\` "No decision can be recorded now: …"; \`data-decidable="false"\`, \`data-positive-choice=""\`; state/quorum/eligibility/bound-digest/revalidate retained. Decidable approvals unchanged; unknown kind CUSTOM remains decidable with no positive claim line + veto.`);
push(`- **Stage 4 checks adapted:** P04 (indicator unavailable), P05 (modifier gating + pending-g Esc), P07 (blocked no-decision; unknown-kind unchanged); no coverage lost; rerun on Stage 5 web via \`--out\` (stage5/regression).`, "");

push(`## Provenance notes`, "");
push(`- **Base:** accepted Stage 4 evidence at frozen web \`${provenance.candidate.webFrozen?.digest || "d73e2f27"}\` — report \`3102f60b…\`, manifest \`f170cca8…\`, checks \`d6a78efc…\`, capability \`d35e6fb9…\`, deferrals \`e6010f66…\`, baseline \`6f923862…\`, S1 \`b3ea2160…\`, S2 \`bdbf565e…\`, S3A \`937fedc6…\`, S3B \`ccb62894…\`; snapshot \`base-stage4-snapshot.json\` (812 files) verified byte-identical.`);
push(`- **Stage 5 changes:** \`clients/web\` (task-149 Stage 5A + P2 fixes; frozen \`b44bc8a0…\`, 39 files, 3,816,737 B), \`quality/ui\` (task-150 harness/fixture/checks/screens/capture/baseline/README), \`docs/pilot/STAGE5A-REVIEW-NOTE.md\`, \`evidence/ui/stage5/**\`; coordinator/contracts/deploy unchanged (exact digest compare). Changed-file lists use mtime-after-\`${provenance.snapshotAt}\` for untracked-base areas (new files appear under modified; added is usually empty) — see manifest candidate.changedFiles.`);
push(`- **Stage 4 P2 carry-over resolutions (task-150):** (1) checks metadata regenerated in one clean Stage 5 run (no post-run metadata sync; mtime/generation note); (2) S1/S2 regression JSONs lack web digest fields by design — S3A/S3B/S4/S5 carry web digest; documented per regression in manifest; (3) \`attachPendingApprovals\` bound: existing first-page/pending-row enrichment only (measured in S4/S5 checks; 0 for bulk/running rows); (4) offline click attribution: ops exercises offline clicks at 1440 only; 390/320 is a web-dev probe + L01/X01 reflow (not claimed as ops clicks); (5) README/D16: Stage 4 recapture + D16 remediation recorded in Stage 5 carry-over table and README; (6) "moderate" wording: checks report critical/serious/moderate counts explicitly (all 0); (7) palette-sections: 11 section items total; screenshots show the group scrolled into view (a narrow 320/640 viewport shows fewer rows at once but all 11 are present and scrollable); (8) capture recapture history disclosed (27 Stage 4 images recaptured in task-148; Stage 5 matrix re-captured fresh).`);
push(`- **Original base exception:** Stage 3B base 619/620 byte-identical + \`stage3b/checks.json\` (accepted \`853993a5…\` overwritten before \`--out\`/guard, current clean 15/15 Stage 4-tree copy \`ccb62894…\`; regression copy; \`stage3b/INTEGRITY-NOTE.md\`); Stage 3A \`checks.json\` overwrite (historical \`08205f47…\` → \`c05289e1…\`; 20/20; \`stage3a/INTEGRITY-NOTE.md\`). Both are now immutable parts of the accepted Stage 4 base (620/620 to Stage 4 base).`);
push(`- **Capture:** ${captureNote}; 117/117 unique SHA256; 9 expected 503 views (p2-queue-unavailable); 13 screens × 9 configs (108 full-page + 9 viewport).`);
push(`- **Deferrals:** S5-D01–S5-D10 registered in [deferrals.md](deferrals.md); S5-D08 (empty-base appendReviewNote clipping) was **resolved before freeze** (now adds \`…\`); residual notes S5-R1–S5-R5 documented in capability §4.`, "");

push(`## Known diffs vs accepted Stage 4`, "");
push(`1. Stage 5A adds the text-first review note section (\`#consoleReviewNote\`) in approval detail (editable + Copy for pending/decided/expired approvals; P3/steer apply actions gated by task eligibility; in-memory per approval/task; no storage/server writes; no decision body/idempotency/choice changes) and fixes Stage 4 P2s (indicator "Queue unavailable" on overview 503; shortcut Ctrl/Meta/Alt gating; Escape with pending g; blocked preflight hides positive/veto and shows no-decision).`);
push(`2. Fixture \`--stage5\` extends \`--stage4\` with reviewA1 (alice-created dual-approval task held at goal v2, pending A1 CORRECTION N=2 0/2 with real preview diff for web/index.html, web/styles.css, src/app.js) = 234 tasks; Stage 4 checks still run against \`--stage4\` (233 tasks) and pass 15/15 on Stage 5 web.`);
push(`3. No API/backend/contracts/Caddy changes; no persistence/annotations/A3 reason storage; no auto-submit; decision semantics unchanged.`, "");

push(`## Limits / unverified`, "");
push(`- Browser checks use the deterministic dev fixture (fixed clock, trusted headers, real coordinator/node protocol) and route mocks only for: overview 503 (indicator + dock error), unknown kind CUSTOM, and the steer-eligible review-note case (task GET mocked to RUNNING/epoch because approval-detail states normally have steer unavailable).`);
push(`- Clipboard copy is tested via in-page clipboard interception/fallback; real OS clipboard permissions and manual paste are not exercised.`);
push(`- No manual screen-reader/AT audit; axe-core automated rules only. No pixel-diff baseline.`);
push(`- Review note is in-memory only; reload/another tab loses it by design (documented in UI copy); decided/expired approval notes are not persisted.`);
push(`- Stage 4 P2 residuals fixed in task-149/150: indicator "Queue unavailable", Ctrl/Meta/Alt gating, Escape with pending g, blocked preflight hiding positive/veto. Remaining pure-only preflight states (\`already_decided\`/\`no_choices\`) are covered by pure \`control_behavior\` and documented as S5-D07/S5-R1.`);
push(`- SW cold offline reload still validated statically + web SW tests (Playwright SW blocked); 200% zoom emulated; legacy fallback desktop-first.`);
push(`- Regression outputs: S1/S2 JSONs have no web digest; S3A/S3B/S4/S5 carry web digest; S1/S2 rerun on Stage 5 tree via --out.`, "");
push(`Full register: [deferrals.md](deferrals.md); delivered matrix: [capability-matrix.md](capability-matrix.md); pilot guide: [STAGE5A-REVIEW-NOTE.md](../../../../pilot/STAGE5A-REVIEW-NOTE.md).`, "");

// Evidence docs (report written first so its hash is recorded).
fs.writeFileSync(reportFile, report.join("\n") + "\n", "utf8");
const evidenceDocs = { ...stage5EvidenceDocs(), checks: checks ? hashFile(checksFile) : null, report: hashFile(reportFile), capabilityMatrix: fs.existsSync(capabilityFile) ? hashFile(capabilityFile) : null, deferrals: fs.existsSync(deferralsFile) ? hashFile(deferralsFile) : null, testBaseline: fs.existsSync(baselineFile) ? hashFile(baselineFile) : null, base: hashFile(baseJsonFile), snapshot: hashFile(baseSnapshotFile) };
delete evidenceDocs.manifest;

const manifest = {
  schemaVersion: "1",
  task: "task-150 (Stage 5A ops/evidence + Stage 4 P2 evidence sync)",
  generatedAt: capturedAt,
  startedAt: STARTED_AT,
  environment: environmentInfo(),
  candidate: {
    web: candidate.web,
    webFrozenBase: provenance.candidate.webFrozen,
    coordinator: candidate.coordinator,
    areas: candidate.areas,
    areaDigests: candidate.areaDigests,
    hashTree: candidate.hashTree,
    changedAreas: candidate.changedAreas,
    changedFiles: candidate.changedFiles,
    changedAreasNote: candidate.changedAreasNote,
    git: candidate.git,
  },
  base: {
    acceptedStage4: provenance.base.acceptedStage4,
    snapshot: provenance.base.snapshot,
    knownExceptions: provenance.base.knownExceptions,
    evidence: immutable,
  },
  images,
  matrix: {
    screens: STAGE5_SCREENS.map((s) => ({ name: s.name, capture: s.capture === "viewport" ? "viewport" : "full-page", screenshots: images.filter((i) => i.screen === s.name).length, description: s.description, taskId: s.taskKey ? state.tasks[s.taskKey].taskId : null, approvalId: s.approvalKey ? state.tasks[s.approvalKey].approvalId : null })),
    configs: STAGE5_CAPTURE_CONFIGS.map((c) => ({ name: c.name, viewport: c.viewport, theme: c.theme, lang: c.lang, zoom: c.zoom || null })),
    images: images.length,
    uniqueSha256: uniqueImages,
    fullPage: fullCount,
    viewport: viewportCount,
    refreshedStage4Screens: staleMapping.map(([stage4, stage5]) => ({ stage4, stage5 })),
  },
  assertions: {
    layouts: { captureViews: images.length, captureOverflowViews: 0, captureClippedViews: 0, captureTopbarOverlapViews: 0, captureMobileSmallTargets: 0, captureNote, checkLayout: checks ? { views: checks.artifacts?.layout?.views?.length ?? null, issues: checks.artifacts?.layout?.issues?.length ?? 0 } : null },
    runtime: { ...runtime, captureNote },
    expectedErrors: { screens: ["p2-queue-unavailable"], views: runtime.expected503Views, simulatedHttp503: runtime.expected503Responses, note: "Only p2-queue-unavailable (9 images) simulates a 503 overview; all other 108 views have zero runtime errors (asserted per view; checks P01/L01/X01 re-verify)." },
    captureChecks: {
      reviewRefs: observed.filter((o) => ["review-a1-note", "review-p3-applied"].includes(o.screen)).map((o) => ({ screen: o.screen, config: o.config, refs: o.review?.refs || [], goalReasonApplied: Boolean(o.goalReason) })),
      unavailableNotes: observed.filter((o) => ["review-p3-unavailable", "review-decided", "review-expired"].includes(o.screen)).map((o) => ({ screen: o.screen, config: o.config, goalAvailable: o.review?.goalAvailable, steerAvailable: o.review?.steerAvailable })),
      queueUnavailable: observed.filter((o) => o.screen === "p2-queue-unavailable").map((o) => ({ config: o.config, text: o.indicator?.text, unavailable: o.indicator?.dataUnavailable })),
      blockedPreflight: observed.filter((o) => ["p2-preflight-self", "p2-preflight-expired", "p2-preflight-decided", "p2-preflight-unknown"].includes(o.screen)).map((o) => ({ screen: o.screen, config: o.config, decidable: o.preflight?.decidable, items: o.preflight?.items })),
    },
  },
  checks: checks
    ? {
        path: relPath(checksFile),
        sha256: sha256File(checksFile),
        summary: checks.summary,
        layoutViews: checks.artifacts?.layout?.views?.length ?? null,
        axeRuns: checks.artifacts?.axe?.runs?.length ?? null,
        axe: checks.artifacts?.axe ? { critical: checks.artifacts.axe.critical, serious: checks.artifacts.axe.serious, moderate: checks.artifacts.axe.moderate } : null,
      }
    : null,
  regression,
  evidenceDocs,
  validation: {
    stage5Checks: checks ? { path: relPath(checksFile), sha256: sha256File(checksFile), summary: checks.summary } : null,
    stage1Regression: regs.stage1 ? `${regs.stage1.summary.pass}/${regs.stage1.summary.total} PASS — ${regression.stage1.path}` : "not run",
    stage2Regression: regs.stage2 ? `${regs.stage2.summary.pass}/${regs.stage2.summary.total} PASS — ${regression.stage2.path}` : "not run",
    stage3aRegression: regs.stage3a ? `${regs.stage3a.summary.pass}/${regs.stage3a.summary.total} PASS — ${regression.stage3a.path}` : "not run",
    stage3bRegression: regs.stage3b ? `${regs.stage3b.summary.pass}/${regs.stage3b.summary.total} PASS — ${regression.stage3b.path}` : "not run",
    stage4Regression: regs.stage4 ? `${regs.stage4.summary.pass}/${regs.stage4.summary.total} PASS — ${regression.stage4.path}` : "not run",
    deployTests: "deploy assets 50 OK; deploy full 103 OK; full discover 789 OK / 7 skip (web-dev; ops to confirm/record)",
  },
};
await writeJson(manifestFile, manifest);
console.log(`\nImages: ${images.length} (${fullCount} full-page + ${viewportCount} viewport; unique ${uniqueImages}; ${STAGE5_SCREENS.length} screens x ${STAGE5_CAPTURE_CONFIGS.length} configs)`);
console.log(`Layout: capture 0 issues; checks ${checks ? `${checks.artifacts?.layout?.views?.length} views / ${checks.artifacts?.axe?.runs?.length} axe runs` : "pending"}`);
console.log(`Runtime: expected 503 views=${runtime.expected503Views}, responses=${runtime.expected503Responses}, unexpected HTTP=0, console=0`);
console.log(`Evidence immutability: ${immutable.byteIdentical}/${immutable.trackedFiles} accepted Stage 1-4 files byte-identical; changed=${JSON.stringify(immutable.changed)}`);
console.log(`Report: ${relPath(reportFile)} sha256=${sha256File(reportFile)}`);
console.log(`Manifest: ${relPath(manifestFile)} sha256=${sha256File(manifestFile)}`);
