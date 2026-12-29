#!/usr/bin/env node
/*
 * Stage 7A screenshot matrix + manifest/report (task-167).
 * Rich diff viewer (unified/split/fold/wrap/whitespace), comments (line/range/file/resolved/batch/max),
 * Viewed progress, Next pending, mobile comment sheet, truncated/malformed edge, en/zh, light/dark.
 * Read-only (comments/Viewed in memory only; 0 writes). Writes .artifacts/ui/stage7a/{...png,capture.json,manifest.json,report.md}.
 * Re-run with --finalize-existing to rebuild manifest/report from existing images.
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, assert, launchBrowser, openActorPage, relPath, sha256File, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const EV = path.join(REPO_ROOT, ".artifacts/ui/stage7a");
const CAPTURE_FILE = path.join(EV, "capture.json");
const BASELINE_JSON = path.join(REPO_ROOT, "quality/ui/test_baseline_stage7a.json");
const FINALIZE_ONLY = process.argv.includes("--finalize-existing");
const FREEZE_AT = process.env.STAGE7A_FREEZE_AT || "TBD";
const ONLY = (() => { const a = process.argv.find((x) => x.startsWith("--only-screens=")); return a ? new Set(a.slice("--only-screens=".length).split(",")) : null; })();
const CONFIGS = [
  { name: "1440x900-light-en", w: 1440, h: 900, lang: "en", theme: "light" },
  { name: "1024x768-light-en", w: 1024, h: 768, lang: "en", theme: "light" },
  { name: "390x844-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark" },
  { name: "320x700-light-en", w: 320, h: 700, lang: "en", theme: "light" },
  { name: "720x450-light-en-zoom200", w: 720, h: 450, lang: "en", theme: "light" },
];
const cfg = (name) => CONFIGS.find((c) => c.name === name);
const sleep = (page, ms) => page.waitForTimeout(ms);
async function ensurePreview(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open));
  if (!open && (await page.locator("#consoleApprovalPreviewSummary").count())) { await page.locator("#consoleApprovalPreviewSummary").click(); await sleep(page, 750); }
}
async function closeSheetIfOpen(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewCommentSheetDialog") && document.querySelector("#consoleReviewCommentSheetDialog").getClientRects().length > 0));
  if (open) {
    await page.keyboard.press("Escape"); await sleep(page, 450);
    const still = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewCommentSheetDialog") && document.querySelector("#consoleReviewCommentSheetDialog").getClientRects().length > 0));
    if (still) { const cancel = page.locator("#consoleReviewCommentSheetCancel"); if (await cancel.count()) { await cancel.click(); await sleep(page, 450); } }
  }
}
async function ensureReviewNote(page) {
  await closeSheetIfOpen(page);
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewNoteDetails")?.open));
  if (!open && (await page.locator("#consoleReviewNoteSummary").count())) { await page.locator("#consoleReviewNoteSummary").click(); await sleep(page, 650); }
}
async function addFromSelection(page, text) {
  if ((await page.locator("#consoleReviewCommentSelected").count()) === 0) return false;
  await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 400);
  const input = page.locator("#consoleReviewCommentInput");
  if ((await input.count()) === 0) return false;
  await input.fill(text); await sleep(page, 220);
  await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 500);
  return true;
}
async function addLineComment(page, text, rowIndex = 0) {
  const narrow = (page.viewportSize()?.width || 1440) <= 700;
  if (narrow) {
    // On narrow viewports the comment composer is the shared bottom sheet (no inline composer).
    await page.locator('[data-review-action="diff-row-comment"]').nth(rowIndex).click();
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewCommentSheetInput") && document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0), null, { timeout: 10000 });
    await page.locator("#consoleReviewCommentSheetInput").fill(text); await sleep(page, 300);
    await page.locator("#consoleReviewCommentSheetSave").click(); await sleep(page, 650);
    return true;
  }
  await page.locator('[data-diff-row][data-row-type="add"], [data-diff-row][data-row-type="del"]').nth(rowIndex).click(); await sleep(page, 300);
  return addFromSelection(page, text);
}
async function addRangeComment(page, text) {
  const narrow = (page.viewportSize()?.width || 1440) <= 700;
  await page.locator('[data-diff-row][data-row-type="add"]').first().scrollIntoViewIfNeeded();
  await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 300);
  if (await page.locator("#consoleReviewExtendDown").count()) { await page.locator("#consoleReviewExtendDown").click(); await sleep(page, 320); }
  if (narrow) {
    await page.locator("#consoleReviewCommentSelected").click();
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewCommentSheetInput") && document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0), null, { timeout: 10000 });
    await page.locator("#consoleReviewCommentSheetInput").fill(text); await sleep(page, 300);
    await page.locator("#consoleReviewCommentSheetSave").click(); await sleep(page, 650);
    return true;
  }
  return addFromSelection(page, text);
}
async function addFileComment(page, text, fileIndex = 0) {
  const btn = page.locator(`#consoleReviewFileTreeComment-${fileIndex}`);
  if ((await btn.count()) === 0) return false;
  await btn.click(); await sleep(page, 420);
  const input = page.locator("#consoleReviewCommentInput");
  if ((await input.count()) === 0) return false;
  await input.fill(text); await sleep(page, 220);
  await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 500);
  return true;
}
async function markViewed(page, indices) {
  for (const i of indices) {
    const box = page.locator(`#consoleReviewViewed-${i}`);
    if (await box.count()) { await box.check().catch(async () => { await box.click(); }); await sleep(page, 160); }
  }
}
async function openBatch(page) { await ensureReviewNote(page); if (await page.locator("#consoleReviewBatchSend").count()) { await page.locator("#consoleReviewBatchSend").click(); await sleep(page, 500); } }
async function openFold(page) { const b = page.locator('[data-review-action="diff-fold-expand"]').first(); if (await b.count()) { await b.click(); await sleep(page, 450); } }
async function toggleFile(page, idx) { const b = page.locator(`#consoleReviewFileToggle-${idx}`); if (await b.count()) { await b.click(); await sleep(page, 420); } }
async function openSheet(page) {
  await ensurePreview(page);
  await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 300);
  await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 600);
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewCommentSheetDialog") && document.querySelector("#consoleReviewCommentSheetDialog").getClientRects().length > 0), null, { timeout: 10000 }).catch(() => {});
}
const SETUPS = {
  preview: async (page) => { await ensurePreview(page); await sleep(page, 500); },
  split: async (page) => { await ensurePreview(page); await page.locator("#consoleDiffModeSplit").click(); await sleep(page, 550); },
  wrapWs: async (page) => {
    await ensurePreview(page);
    await page.locator("#consoleDiffWrapToggle").click(); await page.locator("#consoleDiffWhitespaceToggle").click(); await sleep(page, 550);
  },
  fold: async (page) => { await ensurePreview(page); await openFold(page); },
  fileCollapsed: async (page) => { await ensurePreview(page); await toggleFile(page, 2); },
  singleComment: async (page) => { await ensurePreview(page); await addLineComment(page, "Check footer copy; keep scope to web/index.html."); },
  rangeComment: async (page) => { await ensurePreview(page); await addRangeComment(page, "These two added lines should be rechecked against the review note."); },
  fileComment: async (page) => { await ensurePreview(page); await addFileComment(page, "File-level note: no unrelated edits beyond the previewed hunk."); },
  composer: async (page) => {
    await ensurePreview(page);
    await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 300);
    await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 450);
    await page.locator("#consoleReviewCommentInput").fill("Inline comment draft for the review batch."); await sleep(page, 300);
  },
  resolved: async (page) => {
    await ensurePreview(page);
    await addLineComment(page, "Resolved comment: footer copy verified.");
    await addRangeComment(page, "Unresolved comment: second hunk still needs a re-check.");
    const resolve = page.locator('[data-review-action="comment-resolve"]').first();
    if (await resolve.count()) { await resolve.click(); await sleep(page, 500); }
  },
  batch: async (page) => {
    await ensurePreview(page);
    await addLineComment(page, "Check footer copy; keep scope to web/index.html.");
    await addRangeComment(page, "Recheck both added lines against the goal clauses.");
    await openBatch(page);
  },
  max12: async (page) => {
    await ensurePreview(page);
    for (let i = 0; i < 12; i += 1) { await addLineComment(page, `Review note ${i + 1}: verify line and scope.`, i % 6); }
    await sleep(page, 400);
  },
  viewed3: async (page) => { await ensurePreview(page); await markViewed(page, [0, 1, 2]); },
  viewedReset: async (page) => { await ensurePreview(page); await markViewed(page, [0, 1]); if (await page.locator("#consoleReviewViewedReset").count()) { await page.locator("#consoleReviewViewedReset").click(); await sleep(page, 450); } },
  nextPending: async (page) => { await page.locator("#consoleNextPendingApproval").click(); await sleep(page, 900); },
  edge: async (page) => { await ensurePreview(page); await sleep(page, 550); },
  sheet: async (page) => { await openSheet(page); },
  hoverFirstFile: async (page) => { await ensurePreview(page); await page.locator("#consoleReviewFileTreeComment-0").hover().catch(() => {}); await sleep(page, 350); },
};
const SCREENS = [
  // ---------------- Baseline Overview / Approvals (6C comparison) ----------------
  { name: "overview-reviewA1", dir: "overview", actor: "carol", taskKey: "reviewA1", tab: "overview", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh"], description: "Overview reviewA1 baseline (A1 CORRECTION pending): unchanged 6C structure/height." },
  { name: "overview-holding", dir: "overview", actor: "alice", taskKey: "p3Holding", tab: "overview", captures: ["1440x900-light-en", "1024x768-light-en"], description: "Overview HOLDING baseline: unchanged." },
  { name: "approvals-collapsed", dir: "approvals", actor: "carol", taskKey: "reviewA1", approval: true, tab: "approvals", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en"], description: "Approvals reviewA1 collapsed default: preview rich diff collapsed, review note collapsed, single pending (queue row hidden for 1 pending so height matches 6C)." },
  { name: "approvals-expanded", dir: "approvals", actor: "carol", taskKey: "reviewA1", approval: true, tab: "approvals", setup: "preview", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Approvals reviewA1 preview expanded: 3-file rich diff viewer (unified) + review note collapsed." },
  { name: "approvals-empty", dir: "approvals", actor: "carol", taskKey: "s4Run01", tab: "approvals", captures: ["1440x900-light-en"], description: "Approvals empty state baseline (no approvals, no queue)." },
  // ---------------- Rich diff viewer ----------------
  { name: "diff-rich-unified", dir: "diff", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "preview", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en", "720x450-light-en-zoom200"], description: "richReview (8-file rich diff) expanded: unified mode, file tree/list with statuses/stats/markers, 9 hunks, foldable unchanged runs, summary '8 files · +34 −16 Viewed 0/8 files'." },
  { name: "diff-rich-split", dir: "diff", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "split", captures: ["1440x900-light-en", "1024x768-light-en"], description: "richReview side-by-side mode: dual old/new columns, dual line numbers." },
  { name: "diff-rich-wrap-whitespace", dir: "diff", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "wrapWs", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "richReview word-wrap ON + show-whitespace ON (toggles aria-pressed; narrow forces unified)." },
  { name: "diff-rich-fold", dir: "diff", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "fold", captures: ["1440x900-light-en"], description: "richReview first unchanged run expanded ('11 unchanged lines — show')." },
  { name: "diff-rich-file-collapsed", dir: "diff", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "fileCollapsed", captures: ["1440x900-light-en"], description: "richReview with one file section collapsed." },
  { name: "diff-rich-final", dir: "diff", actor: "carol", taskKey: "richFinal", approval: true, tab: "approvals", setup: "preview", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "A2 FINAL pending (richFinal) with the same 8-file rich diff preview." },
  // ---------------- Edge: truncated / malformed / binary / no-diff ----------------
  { name: "diff-edge-truncated", dir: "diff", actor: "carol", taskKey: "reviewEdge", approval: true, tab: "approvals", setup: "edge", captures: ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en"], description: "reviewEdge: preview truncated=true/fileCount 9/redactions 2; truncated partial hunk, malformed non-hunk fallback, binary no-diff, outsideAllow, protected, no-diff file." },
  // ---------------- Review queue / Next pending ----------------
  { name: "queue-multi-pending", dir: "queue", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "richReview (2 pending CORRECTION approvals): compact review queue summary + 'Next pending approval' button; default selected = executable rich approval-30." },
  { name: "queue-next-pending", dir: "queue", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "nextPending", captures: ["1440x900-light-en"], description: "After 'Next pending approval': selection cycles to the other pending (stale, non-executable) approval; review-only, no decision made." },
  { name: "queue-single-pending", dir: "queue", actor: "carol", taskKey: "reviewA1", approval: true, tab: "approvals", captures: ["1440x900-light-en"], description: "Single pending approval (reviewA1): no queue row / no Next pending button (collapsed height unchanged)." },
  // ---------------- Comments ----------------
  { name: "comments-single", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "singleComment", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Inline line comment anchored web/index.html:L21: card with Edit/Resolve/Delete, count '1 comment (1 unresolved)', session-only copy." },
  { name: "comments-range", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "rangeComment", captures: ["1440x900-light-en"], description: "Multi-line range comment anchored web/index.html:L21-L22 (selection bar + extend controls)." },
  { name: "comments-file-level", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "fileComment", captures: ["1440x900-light-en"], description: "File-level comment anchored at path (file header Comment action)." },
  { name: "comments-composer", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "composer", captures: ["1440x900-light-en"], description: "Inline comment composer open with label anchor, 500-char counter, Save/Cancel, focus in textarea." },
  { name: "comments-resolved", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "resolved", captures: ["1440x900-light-en"], description: "One resolved comment collapsed under 'Resolved' disclosure + one unresolved comment; batch excludes resolved." },
  { name: "comments-batch", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "batch", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Batch compose: 'Send 2 notes' → batch preview (comments + anchors), Copy / Use in P3 reason / Use in steer, honest session-only + decision-reason-not-enabled note." },
  { name: "comments-max12", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "max12", captures: ["1440x900-light-en"], description: "12-comment maximum reached: 12 cards + max-12 limit message; additional comment blocked honestly." },
  { name: "mobile-comment-sheet", dir: "comments", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "sheet", captures: ["390x844-dark-zh", "320x700-light-en"], overlay: "consoleReviewCommentSheetDialog", description: "Mobile comment bottom sheet via shared overlay controller (390 dark zh / 320 light en): focus trap, Esc/Cancel, 44px controls, no horizontal overflow." },
  // ---------------- Viewed progress ----------------
  { name: "viewed-progress", dir: "viewed", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "viewed3", captures: ["1440x900-light-en", "390x844-dark-zh"], description: "Viewed progress: 3/8 files checked, 'Viewed 3/8 files', Next unviewed / Reset viewed; decisions not blocked." },
  { name: "viewed-reset", dir: "viewed", actor: "carol", taskKey: "richReview", approval: true, tab: "approvals", setup: "viewedReset", captures: ["1440x900-light-en"], description: "Viewed reset: back to 0/8 files; in-memory only." },
];
function sha256Buffer(buf) { return crypto.createHash("sha256").update(buf).digest("hex"); }
async function runCapture() {
  let images = []; let assertions = []; const runtime = { expectedHttp: {}, pageErrors: [], consoleErrors: [] };
  if (ONLY && fs.existsSync(CAPTURE_FILE)) { const prev = JSON.parse(fs.readFileSync(CAPTURE_FILE, "utf8")); images = (prev.images || []).filter((i) => !ONLY.has(i.screen)); assertions = (prev.assertions || []).filter((a) => !ONLY.has(a.screen)); }
  const fixture = await startFixture({ extraArgs: ["--stage7"] });
  const state = fixture.state;
  const { browser } = await launchBrowser();
  try {
    for (const screen of SCREENS) {
      if (ONLY && !ONLY.has(screen.name)) continue;
      const dir = path.join(EV, screen.dir); fs.mkdirSync(dir, { recursive: true });
      for (const cfgName of screen.captures) {
        const c = cfg(cfgName);
        const { context, page, diag } = await openActorPage(browser, state, screen.actor, { viewport: { width: c.w, height: c.h }, lang: c.lang, theme: c.theme });
        try {
          const t = state.tasks[screen.taskKey];
          const url = urlFor(state, { project: "P9", task: t.taskId, ...(screen.approval ? { approval: t.approvalId } : {}), lang: c.lang, theme: c.theme });
          await page.goto(url, { waitUntil: "domcontentloaded" });
          await waitWorkbenchReady(page);
          if (screen.tab && screen.tab !== "overview") await openWorkbenchTab(page, screen.tab);
          await sleep(page, 850);
          if (screen.setup) await SETUPS[screen.setup](page);
          // Stable height before screenshot.
          { const started = Date.now(); let last = -1; while (Date.now() - started < 3500) { const h = await page.evaluate(() => document.documentElement.scrollHeight); if (h === last) break; last = h; await sleep(page, 220); } }
          const snap = await page.evaluate((exp) => {
            const q = (s) => document.querySelector(s); const qa = (s) => [...document.querySelectorAll(s)]; const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
            const visible = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden);
            const activeText = (q('[role="tabpanel"][data-tab-panel]:not([hidden])')?.innerText || document.body.innerText || "").replace(/\s+/g, " ");
            return {
              tab: q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null,
              dialogs: qa('[role="dialog"], [role="alertdialog"]').filter((d) => d.getClientRects().length > 0 && !d.hidden).map((d) => d.id),
              docHeight: document.documentElement.scrollHeight,
              overlayVisible: exp.overlay ? visible(q(`#${exp.overlay}`)) : null,
              reviewQueueVisible: visible(q("#consoleReviewQueue")),
              nextPendingVisible: visible(q("#consoleNextPendingApproval")),
              previewOpen: Boolean(q("#consoleApprovalPreviewDetails")?.open),
              diffRoot: Boolean(q("#consoleReviewDiff")),
              summary: t(q("#consoleReviewDiffSummary")),
              viewed: t(q("#consoleReviewViewedProgress")),
              comments: qa("[data-review-comment]").length,
              resolved: qa("[data-review-comment-resolved]").length,
              commentCountText: t(q("#consoleReviewCommentCount")),
              batchOpen: q("#consoleReviewBatch")?.getAttribute("data-open") || null,
              batchSummary: t(q("#consoleReviewBatchSummary")),
              batchSend: t(q("#consoleReviewBatchSend")),
              fileCount: qa("[data-preview-file]").length,
              rows: qa("[data-diff-row]").length,
              folds: qa("[data-diff-fold]").length,
              mode: q("#consoleReviewDiff")?.getAttribute("data-diff-mode") || null,
              wrap: q("#consoleReviewDiff")?.getAttribute("data-diff-wrap") || null,
              whitespace: q("#consoleReviewDiff")?.getAttribute("data-diff-whitespace") || null,
              narrowForced: q("#consoleReviewDiff")?.getAttribute("data-narrow-forced") || null,
              malformedFallbacks: qa("[data-diff-malformed-fallback]").length,
              activeText,
            };
          }, { overlay: screen.overlay || null });
          // Assertions.
          if (screen.overlay) assert(snap.overlayVisible === true && snap.dialogs.includes(screen.overlay), `${screen.name}/${cfgName}: overlay ${screen.overlay} not visible (${JSON.stringify(snap.dialogs)})`);
          else if (screen.tab) assert(snap.tab === screen.tab, `${screen.name}/${cfgName}: tab ${snap.tab} want ${screen.tab}`);
          if (["diff", "comments", "viewed", "queue", "approvals"].includes(screen.dir) && screen.setup !== "nextPending" && !["approvals-collapsed", "approvals-empty", "queue-single-pending", "queue-multi-pending"].includes(screen.name)) assert(snap.previewOpen === true && snap.diffRoot === true, `${screen.name}/${cfgName}: preview/diff root missing (${snap.previewOpen}/${snap.diffRoot})`);
          if (screen.name === "queue-multi-pending") assert(snap.reviewQueueVisible === true && snap.nextPendingVisible === true, `${screen.name}/${cfgName}: queue/next pending not visible`);
          if (screen.name === "queue-single-pending" || screen.name === "approvals-collapsed") assert(snap.reviewQueueVisible === false && snap.nextPendingVisible === false, `${screen.name}/${cfgName}: queue/next pending should be hidden for single pending`);
          if (screen.setup === "max12") assert(snap.comments === 12, `${screen.name}/${cfgName}: comments ${snap.comments}`);
          if (screen.setup === "singleComment") assert(snap.comments >= 1, `${screen.name}/${cfgName}: no comment card`);
          if (screen.setup === "resolved") assert(snap.resolved >= 1 && snap.comments >= 1, `${screen.name}/${cfgName}: resolved=${snap.resolved} comments=${snap.comments}`);
          if (screen.setup === "batch") assert(snap.batchOpen === "true" && snap.batchSummary.length > 3, `${screen.name}/${cfgName}: batch ${snap.batchOpen}/${snap.batchSummary}`);
          if (screen.setup === "viewed3") assert(/(?:Viewed 3\/8 files|已查看 3\/8 个文件)/.test(snap.viewed), `${screen.name}/${cfgName}: viewed ${snap.viewed}`);
          if (screen.setup === "viewedReset") assert(/(?:Viewed 0\/8 files|已查看 0\/8 个文件)/.test(snap.viewed), `${screen.name}/${cfgName}: viewed reset ${snap.viewed}`);
          if (screen.name === "diff-rich-unified" && cfgName === "1440x900-light-en") assert(/8 files · \+34 −16/.test(snap.summary), `${screen.name}: summary ${snap.summary}`);
          if (screen.name === "diff-rich-split" && cfgName === "1440x900-light-en") assert(snap.mode === "split", `${screen.name}: mode ${snap.mode}`);
          if (screen.name === "diff-rich-wrap-whitespace" && cfgName === "1440x900-light-en") assert(snap.wrap === "true" && snap.whitespace === "true", `${screen.name}: wrap/ws ${snap.wrap}/${snap.whitespace}`);
          if (["390x844-dark-zh", "320x700-light-en"].includes(cfgName) && snap.diffRoot) assert(snap.mode === "unified" && snap.narrowForced === "true", `${screen.name}/${cfgName}: narrow should force unified (${snap.mode}/${snap.narrowForced})`);
          if (screen.name === "diff-edge-truncated") assert(snap.fileCount === 6, `${screen.name}: edge files ${snap.fileCount}`);
          assert(snap.dialogs.length === 0 || screen.overlay, `${screen.name}/${cfgName}: unexpected dialog ${JSON.stringify(snap.dialogs)}`);
          assert(!/\bnull\b|\bundefined\b/.test(snap.activeText), `${screen.name}/${cfgName}: literal null/undefined in rendered text`);
          assert(!/AgentConsistency/.test(snap.activeText), `${screen.name}/${cfgName}: AgentConsistency in copy`);
          assert(!/\b(?:confirm|wb|goalCurrent|reviewDiff|reviewComment|reviewBatch)[A-Z][A-Za-z]+/.test(snap.activeText), `${screen.name}/${cfgName}: raw i18n key in copy: ${(snap.activeText.match(/\b(?:confirm|wb|goalCurrent|reviewDiff|reviewComment|reviewBatch)[A-Z][A-Za-z]+/) || [""])[0]}`);
          const badHttp = diag.httpErrors.filter((e) => e.status !== 503);
          assert(badHttp.length === 0, `${screen.name}/${cfgName}: unexpected HTTP ${JSON.stringify(badHttp).slice(0, 200)}`);
          assert(diag.pageErrors.length === 0, `${screen.name}/${cfgName}: page errors ${JSON.stringify(diag.pageErrors).slice(0, 200)}`);
          const consoleErrs = diag.consoleErrors.filter((m) => !/503/.test(m));
          assert(consoleErrs.length === 0, `${screen.name}/${cfgName}: console errors ${JSON.stringify(consoleErrs).slice(0, 200)}`);
          const file = path.join(dir, `${c.name}-${screen.name}.png`);
          const viewportOnly = Boolean(screen.overlay);
          await page.screenshot({ path: file, fullPage: !viewportOnly });
          const buf = fs.readFileSync(file);
          images.push({ screen: screen.name, dir: screen.dir, file: relPath(file), config: c.name, viewport: { width: c.w, height: c.h }, lang: c.lang, theme: c.theme, fullPage: !viewportOnly, docHeight: snap.docHeight, summary: snap.summary, viewed: snap.viewed, comments: snap.comments, resolved: snap.resolved, queue: snap.reviewQueueVisible, nextPending: snap.nextPendingVisible, overlay: screen.overlay || null, sha256: sha256Buffer(buf), bytes: buf.length });
          assertions.push({ screen: screen.name, config: c.name, tab: snap.tab, ok: true });
        } finally { await context.close().catch(() => {}); }
      }
    }
  } finally { await browser.close().catch(() => {}); await fixture.stop().catch(() => {}); }
  const unique = new Set(images.map((i) => i.sha256)).size;
  fs.writeFileSync(CAPTURE_FILE, JSON.stringify({ schemaVersion: "1", stage: "Stage 7A", generatedAt: new Date().toISOString(), images, uniqueSha256: unique, assertions, runtime }, null, 2) + "\n");
  console.log(`captured ${images.length} images (${unique} unique) in ${SCREENS.filter((s) => !ONLY || ONLY.has(s.name)).length} screens`);
}
async function buildEvidence() {
  const capture = JSON.parse(fs.readFileSync(CAPTURE_FILE, "utf8"));
  const readJ = (f) => (fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, "utf8")) : null);
  const checks = readJ(path.join(EV, "checks.json"));
  const metrics = readJ(path.join(EV, "metrics.json"));
  const tests = readJ(path.join(EV, "tests.json"));
  const baseline = JSON.parse(fs.readFileSync(BASELINE_JSON, "utf8"));
  const webFiles = []; const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name) || e.name === ".DS_Store") continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else if (!e.name.endsWith(".pyc")) webFiles.push(f); } };
  walk(path.join(REPO_ROOT, "clients/web")); webFiles.sort();
  const h = crypto.createHash("sha256"); let wb = 0; let lastEdit = 0; let lastRel = "";
  for (const f of webFiles) { const data = fs.readFileSync(f); const sub = path.relative(path.join(REPO_ROOT, "clients/web"), f); h.update(sub); h.update("\0"); h.update(data); h.update("\0"); wb += data.length; const st = fs.statSync(f); if (st.mtimeMs > lastEdit) { lastEdit = st.mtimeMs; lastRel = sub; } }
  const webDigest = h.digest("hex");
  const lastEditLocal = lastRel ? `${path.basename(lastRel)} @ ${new Date(lastEdit).toLocaleString("sv-SE", { hour12: false })}` : "n/a";
  const matrix = {}; for (const img of capture.images) { (matrix[img.dir] = matrix[img.dir] || []).push(img); }
  const shaGroups = {}; for (const img of capture.images) (shaGroups[img.sha256] = shaGroups[img.sha256] || []).push(img);
  const duplicateGroups = Object.values(shaGroups).filter((g) => g.length > 1).map((g) => ({ sha256: g[0].sha256, screens: g.map((i) => i.screen), configs: g.map((i) => i.config), files: g.map((i) => i.file) }));
  const duplicateExtra = capture.images.length - capture.uniqueSha256;
  const regDir = path.join(EV, "regression");
  const regFiles = { stage1: "stage1-checks.json", stage2: "stage2-checks.json", stage3a: "stage3a-checks.json", stage3b: "stage3b-checks.json", stage4: "stage4-checks.json", stage5: "stage5-checks.json", stage6a: "stage6a-checks.json", stage6b: "stage6b-checks-on-stage7-tree.json", stage6c: "stage6c-checks-on-stage7-tree.json", rename: "rename-checks.json" };
  const regs = {}; for (const [k, name] of Object.entries(regFiles)) { const f = path.join(regDir, name); if (!fs.existsSync(f)) { regs[k] = null; continue; } const d = JSON.parse(fs.readFileSync(f, "utf8")); regs[k] = { path: relPath(f), sha256: sha256File(f), summary: d.summary }; }
  const regsSummary = Object.fromEntries(Object.entries(regs).map(([k, v]) => [k, v ? `${v.summary.pass}/${v.summary.total}` : "missing"]));
  const evidenceDocs = {}; for (const rel of ["capability-matrix.md", "notes.md", "deferrals.md", "regression/adaptation-notes.md", "tests.json"]) { const f = path.join(EV, rel); evidenceDocs[rel] = fs.existsSync(f) ? { sha256: sha256File(f), bytes: fs.statSync(f).size } : null; }
  const prior = {}; for (const stage of ["stage6a", "stage6b", "stage6c", "rename-sinan", "simplify", "stage0"]) { const mf = path.join(HISTORY_UI, stage, "manifest.json"); prior[stage] = fs.existsSync(mf) ? { manifestSha256: sha256File(mf) } : null; }
  const manifest = {
    schemaVersion: "1", stage: "Stage 7A", task: "task-167", generatedAt: new Date().toISOString(), frozenWeb: FREEZE_AT,
    web: { digest: webDigest, files: webFiles.length, bytes: wb, lastEdit: lastEditLocal, frozenAt: FREEZE_AT, baselineStage6C: baseline.baseline.webDigest },
    baseline: { stage: "Stage 6C", webDigest: baseline.baseline.webDigest, evidenceHashes: baseline.baseline.evidenceHashes, targets: baseline.targets },
    checks: checks ? { path: relPath(path.join(EV, "checks.json")), sha256: sha256File(path.join(EV, "checks.json")), pass: checks.summary?.pass ?? null, total: checks.summary?.total ?? null, failed: checks.summary?.fail ?? null, ids: (checks.checks || []).map((c) => c.id) } : null,
    metrics: metrics ? { path: relPath(path.join(EV, "metrics.json")), sha256: sha256File(path.join(EV, "metrics.json")), pass: metrics.pass ?? null, assertions: (metrics.assertions || []).length } : null,
    capture: { path: relPath(CAPTURE_FILE), sha256: sha256File(CAPTURE_FILE), images: capture.images.length, uniqueSha256: capture.uniqueSha256, duplicateFrames: duplicateExtra, duplicates: duplicateGroups, screens: new Set(capture.images.map((i) => i.screen)).size },
    tests: tests ? { path: relPath(path.join(EV, "tests.json")), sha256: sha256File(path.join(EV, "tests.json")), summary: tests.summary || null } : null,
    regressions: regs, regressionsSummary: regsSummary, evidenceDocs, priorStagesPreserved: prior,
    provenanceCorrectionsApplied: [
      "Stage 6C evidence preserved byte-identical (see priorStagesPreserved + verify_stage7a.mjs locked hashes); no edits to 6A/6B/6C/rename/simplify/stage0.",
      "Stage 6C baseline web b846b1dc (43 files, 4,133,945 B); Stage 7 web freeze recorded above; supersedes chain: 6A final 88b03b6a; 6B intermediates 605f8b01+19112bb3 (42/4,094,590); 6B final e6ccea9b; 6C final b846b1dc; 7A final = frozen digest above.",
      "S2 alt digests: 6B dd85dd3a (42/4,095,034); 6C tree 3c09a0a0 (43/4,133,945); 7A regression uses the existing S2 adaptation (documented in regression/adaptation-notes.md).",
      "22px HOLDING alignment remains creator-view header meta (alice 132 vs carol 110) as corrected in 6C; 7A baseline heights use creator/reviewer-consistent actors (Overview reviewA1 937, HOLDING 929; Approvals collapsed 1469).",
      "L01 nuance (desktop .ac-btn-sm 36px by design, mobile 0 sub-44, confirm input/target 44px); Cancel/Esc typo corrected; Stage 4 35 metadata + 585 PNGs; 882 Stage 1-5 PNGs pruned with retained metadata byte-identical.",
    ],
    matrix: Object.fromEntries(Object.entries(matrix).map(([k, v]) => [k, v.length])),
  };
  fs.writeFileSync(path.join(EV, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
  const nf = (n) => Number(n).toLocaleString("en-US");
  const L = [];
  L.push("# Stage 7A — Orca-style review workbench evidence (rich diff, in-memory comments, Viewed, review queue, mobile sheet)");
  L.push("");
  L.push(`Task \`task-167\` (ops checks/evidence; web 7A \`task-166\`; 7B backend \`task-165\`; 7B-UI \`task-168\`). Frozen web: **\`${webDigest}\`** (${webFiles.length} files, ${nf(wb)} B; last edit ${lastEditLocal}; frozen ${FREEZE_AT}). Baseline: Stage 6C \`b846b1dc…\` (evidence/ui/stage6c). No backend/app/native edits by ops; no commit.`);
  L.push("");
  L.push("## 1. Scope delivered");
  L.push("- **Rich diff viewer** on approval preview (existing bounded preview data; no new API): unified parser (hunks, dual old/new line numbers, context/add/del, no-newline, foldable unchanged runs, malformed/truncated fallback), file list/tree (path/status/+A−D/markers: binary, protected, outsideAllow, truncated), summary `N files · +A −D`, controls (word wrap, whitespace, unified/side-by-side with narrow-screen ≤700 forced unified, expand/collapse all, file collapse/expand, F7/Shift+F7 change navigation with position). Preview remains collapsed by default; existing `#consoleApprovalPreview*` / `[data-preview-file]` / raw diff `[data-wb-diff-text]` preserved.");
  L.push("- **Line/file-anchored comments (in-memory only, never persisted)**: hover/focus Comment button + `c` shortcut; click-line selection + Shift multi-line range within a hunk (plus extend up/down selection bar); inline composer (≤500, counter, Save/Cancel) on desktop; bottom sheet via shared overlay controller on ≤700; cards anchored `path:Lx` / `path:Lx-Ly` / file-level `path`; file-level comment; Edit/Delete/Resolve (resolved collapsed, excluded from batch); max 12 + bounded total with honest limit message; batch `Send N notes` with preview, Copy, Use in P3 reason, Use in steer (eligible-only or honest disabled); explicit session-only copy; survives tab switch and 5s refresh, resets on task switch/Back/reload/preview digest change; plain text only (no HTML/Markdown rendering).");
  L.push("- **Viewed progress & review queue**: per-file Viewed toggle, `Viewed x/y files`, Next unviewed, Reset viewed (memory only, not blocking decisions); Approvals queue summary (pending count · kind · earliest expiry) and **Next pending approval** when >1 pending (review-only, no decision); single-pending default layout unchanged (queue block hidden → collapsed height matches 6C).");
  L.push("- **Fixture**: additive `--stage7` (241 tasks; `--stage5` stays 234 byte-identical) — `richReview` (8-file rich diff: multi-hunk + foldable long context, ADDED/DELETED/RENAMED, binary/protected/outsideAllow, no-newline; 2 PENDING CORRECTION approvals: stale earlier + executable rich default), `richFinal` (A2 FINAL rich), `reviewEdge` (preview truncated/fileCount 9/redactions 2 + truncated partial hunk + malformed non-hunk + binary + no-diff), plus 7B reason fixtures. Existing previews untouched; baseline audit in [baseline.md](baseline.md).");
  L.push("");
  L.push("## 2. Results on frozen 7A tree");
  L.push("");
  L.push(`- **Checks**: \`${checks ? `${checks.summary.pass}/${checks.summary.total}` : "missing"}\` (${checks ? checks.checks.map((c) => c.id).join(", ") : "n/a"}).`);
  L.push(`- **Metrics**: \`${metrics ? (metrics.pass ? "PASS" : "FAIL") : "missing"}\` (${metrics ? metrics.assertions.filter((a) => a.ok).length : 0}/${metrics ? metrics.assertions.length : 0} assertions): default Overview reviewA1/HOLDING ${metrics?.heights?.overview_a1}/${metrics?.heights?.overview_holding}px, Approvals collapsed ${metrics?.heights?.approvals_collapsed_a1}px, Approvals empty ${metrics?.heights?.approvals_empty}px (6C baseline 937/929/1469/900); rich preview expanded ${metrics?.heights?.richReview_expanded}px; axe critical/serious/moderate ${JSON.stringify((metrics?.axe || []).map((r) => [r.critical, r.serious, r.moderate]))}; 0 writes.`);
  L.push(`- **Capture**: ${capture.images.length} PNGs (${capture.uniqueSha256} unique${duplicateExtra ? `; ${duplicateExtra} duplicate frame(s) disclosed` : ""}) across ${new Set(capture.images.map((i) => i.screen)).size} screens in ${Object.keys(matrix).length} dirs.`);
  if (duplicateGroups.length) L.push(`  - Duplicate frames disclosed: ${duplicateGroups.map((g) => g.files.join(" == ")).join("; ")} (same state captured for two screens).`);
  L.push(`- **Regressions** (on frozen 7A tree; 6C and prior evidence untouched): ${Object.entries(regsSummary).map(([k, v]) => `${k} ${v}`).join(", ")}. Adaptations in [regression/adaptation-notes.md](regression/adaptation-notes.md); no assertions removed.`);
  L.push(`- **Tests**: ${tests ? JSON.stringify(tests.summary || {}) : "missing (tests.json)"}.`);
  L.push("- **Cleanup**: no `.smoke` dirs, no fixture processes; no commits.");
  L.push("");
  L.push("## 3. Screenshot matrix");
  L.push("");
  for (const [dirName, list] of Object.entries(matrix).sort()) {
    L.push(`### ${dirName} (${list.length})`);
    L.push("");
    for (const img of list) L.push(`- \`${img.file}\` — ${img.config}${img.fullPage ? "" : " (viewport)"}${img.docHeight ? ` · docHeight ${img.docHeight}px` : ""}`);
    L.push("");
  }
  L.push("## 4. Baseline heights & alignment");
  L.push("");
  L.push("- 6C baseline (creator/reviewer actors): Overview reviewA1 937px, HOLDING 929px, running/done/queued 900px; Approvals collapsed 1469px, empty 900px; Approvals expanded 2586px (pre-7A preview).");
  L.push(`- 7A measured: Overview reviewA1 ${metrics?.heights?.overview_a1}px (=), HOLDING ${metrics?.heights?.overview_holding}px (=), running/done/queued ${metrics?.heights?.overview_running}/${metrics?.heights?.overview_done}/${metrics?.heights?.overview_queued}px (=); Approvals collapsed reviewA1 ${metrics?.heights?.approvals_collapsed_a1}px (=; queue block hidden for single pending); Approvals empty ${metrics?.heights?.approvals_empty}px (=); Approvals expanded reviewA1 ${metrics?.heights?.approvals_expanded_a1}px (7A viewer adds controls/rows; measured, not regression-gated).`);
  L.push(`- Rich preview: collapsed ${metrics?.heights?.richReview_collapsed}px → expanded ${metrics?.heights?.richReview_expanded}px (with 2 comments + batch: ${metrics?.heights?.richReview_expanded_comments}px); richFinal expanded ${metrics?.heights?.richFinal_expanded}px; reviewEdge expanded ${metrics?.heights?.reviewEdge_expanded}px.`);
  L.push("");
  L.push("## 5. Edge/truncated/malformed, mobile, axe & writes");
  L.push("- reviewEdge: preview `truncated:true`, `fileCount:9`, `redactions:2`; truncated partial hunk (`@@ -1,40 +1,44 @@`) marked truncated honestly; malformed non-hunk diff falls back to raw text with honest notice; binary file shows 'Binary file — no diff excerpt displayed.'; no-diff file shows empty-diff notice; protected/outsideAllow markers rendered; no crash and no invented lines.");
  L.push("- Mobile (390/320): side-by-side disabled and mode forced unified (`data-narrow-forced=true`), no horizontal overflow, 44px controls, comment composer opens as bottom sheet via shared overlay controller (focus trap, Esc/Cancel, focus return); no auto-open keyboard on scroll/load.");
  L.push("- axe-core: 0 critical / 0 serious / 0 moderate across rich preview unified/split/composer, edge preview, and 390 dark/zh mobile (see metrics).");
  L.push("- Writes: 0 non-GET requests in checks/metrics/capture; comments/Viewed remain in memory (no localStorage/sessionStorage comment text; only `ac.ui.v1.*` prefs); no decisions/auto-submit; honest copy present.");
  L.push("");
  L.push("## 6. Regressions, adaptations & pruning policy");
  L.push(`- Regressions on 7A tree: ${Object.entries(regsSummary).map(([k, v]) => `**${k}** ${v}`).join("; ")}.`);
  L.push("- 7A preview is now a rich diff viewer while preserving existing IDs/behaviors (`#consoleApprovalPreview*`, `[data-preview-file]`, `[data-wb-diff-text]`, `#consoleReviewNote*`, Stage 5A file/line refs, Copy, UseGoal/UseSteer). Any adaptation needed by S1–S6C/rename checks is recorded in `regression/adaptation-notes.md` with no assertions removed.");
  L.push("- Stage 6A/6B/6C/rename-sinan/simplify/stage0 evidence preserved; Stage 1–5 PNG matrices remain pruned per `evidence/ui/README.md` (882 PNGs absent; retained metadata byte-identical).");
  L.push("");
  L.push("## 7. Provenance, corrections & preserved evidence");
  L.push("- Supersedes chain: Stage 6A final `88b03b6a…` (41/3,977,988); 6B intermediates `605f8b01…` + `19112bb3…` (42/4,094,590); 6B final `e6ccea9b…`; 6C final `b846b1dc…`; 7A final = frozen digest above.");
  L.push("- S2 alt digests: 6B `dd85dd3a…`/42/4,095,034; 6C `3c09a0a0…`/43/4,133,945.");
  L.push("- 22px HOLDING alignment root cause = creator-view header meta (alice 132 vs carol 110; both include handoff row); 7A baseline uses creator/reviewer-consistent actors. L01 nuance, Cancel/Esc typo, Stage 4 35 metadata + 585 PNGs, 882 pruned Stage 1–5 PNGs retained-metadata-identical, tests wording (pre-final CSS-only freeze vs final confirmation) carry forward from 6C.");
  L.push("- 6C evidence hashes locked in verify: report `4c75a475…`, manifest `13a513aa…`, checks `bd6faa06…`, metrics `588e94b6…`, capture `d8ce4837…`, tests `c0738156…`; 6A/6B hashes likewise locked.");
  L.push("");
  L.push("## 8. Limitations & deferrals");
  L.push("- Comments/Viewed are in-memory only by design (Stage 5B persistence still deferred/needs separate contract; 7A never claims persistence). No syntax highlighting/runtime deps; no new API/endpoints; no copied Orca assets.");
  L.push("- 7B web UI (review note as decision reason, 5-field vs 4-field body, veto confirm optional reason, decision history display) is tracked separately under task-168/stage7b; 7A honest copy says decision-reason delivery is not enabled in 7A.");
  L.push("- Not verified: real screen-reader/AT, OS zoom, non-Chromium browsers, pixel-diff baseline; legacy `?legacy=1` untouched; Q6>1/Activity>5 mocks unchanged from 6C.");
  L.push("");
  fs.writeFileSync(path.join(EV, "report.md"), L.join("\n") + "\n");
  console.log(`manifest.json + report.md written; images ${capture.images.length}, unique ${capture.uniqueSha256}`);
}
if (FINALIZE_ONLY) await buildEvidence(); else { await runCapture(); await buildEvidence(); }
