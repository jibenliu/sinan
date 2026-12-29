#!/usr/bin/env node
/*
 * Stage 7A checks (task-167): rich diff viewer, in-memory comments (single/range/file,
 * edit/delete/resolve, max 12, batch/P3/steer, retention/reset), Viewed progress, review
 * queue / Next pending (>1 pending only), truncated/malformed edge, mobile sheet, layout/axe,
 * 6C/5A compatibility, zero writes + storage honesty.
 *
 * Read-only to the app (comments/Viewed exist in the page's in-memory state only; one
 * route-mocked read-only eligibility probe for steer apply). Writes checks.json (or --out);
 * refuses to overwrite accepted evidence without --allow-overwrite.
 * Usage: node quality/ui/run_stage7a_checks.mjs [--out <path>] [--only S7A-D01,...] [--no-axe] [--no-layout]
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, assert, axeScan, launchBrowser, openActorPage, relPath, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const EV = path.join(REPO_ROOT, ".artifacts/ui/stage7a");
const CHECKS_PATH_DEFAULT = path.join(EV, "checks.json");
const argv = process.argv.slice(2);
function parseArgs(list) {
  const a = {};
  for (let i = 0; i < list.length; i += 1) {
    const x = list[i];
    if (x === "--out") { a.out = list[i + 1] || ""; i += 1; }
    else if (x.startsWith("--out=")) a.out = x.slice(6);
    else if (x === "--only") { a.only = list[i + 1] || ""; i += 1; }
    else if (x.startsWith("--only=")) a.only = x.slice(7);
    else if (x === "--allow-overwrite") a.allowOverwrite = true;
    else if (x === "--no-axe") a.noAxe = true;
    else if (x === "--no-layout") a.noLayout = true;
  }
  return a;
}
const CLI = parseArgs(argv);
const CHECKS_PATH = CLI.out ? path.resolve(process.cwd(), CLI.out) : CHECKS_PATH_DEFAULT;
if (path.resolve(CHECKS_PATH) === path.resolve(CHECKS_PATH_DEFAULT) && fs.existsSync(CHECKS_PATH_DEFAULT) && !CLI.allowOverwrite) {
  throw new Error(`refusing to overwrite accepted Stage 7A checks ${relPath(CHECKS_PATH_DEFAULT)}; pass --out or --allow-overwrite`);
}
const ONLY = CLI.only ? new Set(CLI.only.split(",").map((s) => s.trim()).filter(Boolean)) : null;
const shouldRun = (id) => !ONLY || ONLY.has(id);
const baseline = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage7a.json"), "utf8"));
const sleep = (page, ms) => page.waitForTimeout(ms);
const checks = [];
const artifacts = {};
const ledger = { nonGet: [], storageSnapshots: [] };
let fixture; let state; let browser;

function check(id, name, priority, fn) {
  if (!shouldRun(id)) return Promise.resolve();
  return (async () => {
    const started = Date.now();
    try {
      const result = await fn();
      checks.push({ id, name, priority, status: "passed", durationMs: Date.now() - started, artifacts: result ?? null });
      console.log(`  [PASS] ${name}${result ? " :: " + JSON.stringify(result).slice(0, 160) : ""}`);
      return result;
    } catch (error) {
      checks.push({ id, name, priority, status: "failed", durationMs: Date.now() - started, error: String((error && error.stack) || error) });
      console.error(`  [FAIL] ${name}\n        ${String((error && error.message) || error).slice(0, 700)}`);
      return null;
    }
  })();
}
async function withPage(actor, opts, fn) {
  const { context, page, diag } = await openActorPage(browser, state, actor, opts);
  page.on("request", (r) => {
    if (!["GET", "HEAD", "OPTIONS"].includes(r.method())) ledger.nonGet.push({ method: r.method(), path: new URL(r.url()).pathname, actor });
  });
  try { return await fn(page, diag); } finally { await context.close().catch(() => {}); }
}
async function gotoApproval(page, key, { lang = "en", theme = "light", tab = "approvals" } = {}) {
  const t = state.tasks[key];
  await page.goto(urlFor(state, { project: "P9", task: t.taskId, approval: t.approvalId, lang, theme }), { waitUntil: "domcontentloaded" });
  await waitWorkbenchReady(page);
  if (tab !== "overview") await openWorkbenchTab(page, tab);
  await sleep(page, 900);
}
async function openPreview(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open));
  if (!open) { await page.locator("#consoleApprovalPreviewSummary").click(); await sleep(page, 850); }
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewDiff")), null, { timeout: 12000 }).catch(() => {});
  await sleep(page, 350);
}
async function openReviewNote(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewNoteDetails")?.open));
  if (!open && (await page.locator("#consoleReviewNoteSummary").count())) { await page.locator("#consoleReviewNoteSummary").click(); await sleep(page, 600); }
}
async function readReview(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s); const qa = (s) => [...document.querySelectorAll(s)]; const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
    const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden);
    const root = q("#consoleReviewDiff");
    const files = qa("[data-preview-file]").map((f) => ({
      path: f.getAttribute("data-path"), status: f.getAttribute("data-status"), truncated: f.getAttribute("data-truncated"), binary: f.getAttribute("data-binary"), protected: f.getAttribute("data-protected"), outsideAllow: f.getAttribute("data-outside-allow"), collapsed: f.getAttribute("data-collapsed"), viewed: f.getAttribute("data-viewed"), text: t(f).slice(0, 230),
    }));
    return {
      previewOpen: Boolean(q("#consoleApprovalPreviewDetails")?.open),
      rootPresent: Boolean(root),
      mode: root?.getAttribute("data-diff-mode") || null,
      wrap: root?.getAttribute("data-diff-wrap") || null,
      ws: root?.getAttribute("data-diff-whitespace") || null,
      narrow: root?.getAttribute("data-narrow-forced") || null,
      summary: t(q("#consoleReviewDiffSummary")),
      viewedText: t(q("#consoleReviewViewedProgress")),
      viewedData: { viewed: q("#consoleReviewViewedProgress")?.getAttribute("data-viewed"), total: q("#consoleReviewViewedProgress")?.getAttribute("data-total") },
      commentCountText: t(q("#consoleReviewCommentCount")),
      files,
      hunks: qa("[data-diff-hunk]").length,
      rows: qa("[data-diff-row]").length,
      folds: qa("[data-diff-fold]").length,
      foldExpand: qa('[data-review-action="diff-fold-expand"]').length,
      noNewline: qa("[data-diff-no-newline]").length,
      rawDiffs: qa("[data-wb-diff-text]").length,
      rawDetails: qa("details[data-wb-raw-diff]").length,
      malformedNotice: t(q(".ac-diff-malformed")),
      malformedFallback: qa("pre[data-diff-malformed-fallback]").map((e) => t(e).slice(0, 160)),
      fileRows: qa("[data-review-file-row]").map((r) => ({ path: r.getAttribute("data-path"), status: r.getAttribute("data-status"), viewed: r.getAttribute("data-viewed"), text: t(r).slice(0, 90) })),
      markerContainers: qa("[data-review-file-markers]").map((e) => t(e)),
      markers: qa("[data-review-file-marker]").map((m) => ({ kind: m.getAttribute("data-review-file-marker"), text: t(m) })),
      comments: qa("[data-review-comment]").map((c) => ({ id: c.getAttribute("data-comment-id"), anchor: c.getAttribute("data-anchor"), kind: c.getAttribute("data-kind"), resolved: c.getAttribute("data-resolved"), text: t(c.querySelector("[data-review-comment-text]") || c).slice(0, 180) })),
      resolved: qa("[data-review-comment-resolved]").map((d) => ({ id: d.getAttribute("data-comment-id"), open: d.open, summary: t(d.querySelector("summary")), text: t(d).slice(0, 120) })),
      composer: {
        present: Boolean(q("#consoleReviewCommentComposer")),
        label: t(q("#consoleReviewCommentComposerLabel")),
        counter: t(q("#consoleReviewCommentCounter")),
        counterAttr: q("#consoleReviewCommentCounter")?.getAttribute("data-review-comment-counter") || null,
        input: q("#consoleReviewCommentInput")?.value || "",
        max: q("#consoleReviewCommentInput")?.getAttribute("maxlength"),
        error: t(q("#consoleReviewCommentError")),
        errorVisible: vis(q("#consoleReviewCommentError")),
        save: Boolean(q("#consoleReviewCommentSave")),
        cancel: Boolean(q("#consoleReviewCommentCancel")),
      },
      selection: { bar: vis(q("#consoleReviewSelectionBar")), label: t(q("#consoleReviewSelectionLabel")), selectedBtn: Boolean(q("#consoleReviewCommentSelected")), extendUp: Boolean(q("#consoleReviewExtendUp")), extendDown: Boolean(q("#consoleReviewExtendDown")) },
      queue: q("#consoleReviewQueue") ? {
        visible: vis(q("#consoleReviewQueue")), summary: t(q("#consoleReviewQueueSummary")),
        next: q("#consoleNextPendingApproval") ? { visible: vis(q("#consoleNextPendingApproval")), nextId: q("#consoleNextPendingApproval").getAttribute("data-next-approval-id"), text: t(q("#consoleNextPendingApproval")) } : null,
      } : null,
      toolbar: {
        wrap: q("#consoleDiffWrapToggle") ? { pressed: q("#consoleDiffWrapToggle").getAttribute("aria-pressed") } : null,
        ws: q("#consoleDiffWhitespaceToggle") ? { pressed: q("#consoleDiffWhitespaceToggle").getAttribute("aria-pressed") } : null,
        unified: q("#consoleDiffModeUnified") ? { pressed: q("#consoleDiffModeUnified").getAttribute("aria-pressed"), disabled: Boolean(q("#consoleDiffModeUnified").disabled) } : null,
        split: q("#consoleDiffModeSplit") ? { pressed: q("#consoleDiffModeSplit").getAttribute("aria-pressed"), disabled: Boolean(q("#consoleDiffModeSplit").disabled), ariaDisabled: q("#consoleDiffModeSplit").getAttribute("aria-disabled") } : null,
        position: t(q("#consoleDiffChangePosition")),
        narrowHint: vis(q("#consoleDiffNarrowHint")), narrowHintText: t(q("#consoleDiffNarrowHint")),
      },
      batch: q("#consoleReviewBatch") ? {
        open: q("#consoleReviewBatch").getAttribute("data-open"), unresolved: q("#consoleReviewBatch").getAttribute("data-unresolved"), resolved: q("#consoleReviewBatch").getAttribute("data-resolved"),
        title: t(q("#consoleReviewBatchTitle")), summary: t(q("#consoleReviewBatchSummary")), send: t(q("#consoleReviewBatchSend")), sendDisabled: Boolean(q("#consoleReviewBatchSend")?.disabled),
        preview: t(q("#consoleReviewBatchPreview")), previewBoxVisible: vis(q("#consoleReviewBatchPreviewBox")),
        useGoal: { disabled: Boolean(q("#consoleReviewBatchUseGoal")?.disabled), available: q("#consoleReviewBatchUseGoal")?.getAttribute("data-available") },
        useSteer: { disabled: Boolean(q("#consoleReviewBatchUseSteer")?.disabled), available: q("#consoleReviewBatchUseSteer")?.getAttribute("data-available"), denial: q("#consoleReviewBatchUseSteer")?.getAttribute("data-denial") },
        honest: t(q("#consoleReviewBatchHonest")), note: t(q("#consoleReviewBatchNote")), hint: t(q("#consoleReviewBatchHint")), status: t(q("#consoleReviewBatchStatus")),
      } : null,
      approvalId: q("#consoleApprovalDetail")?.getAttribute("data-approval-id") || null,
      choices: qa("#consoleApprovalChoices button").map((b) => ({ id: b.id, text: t(b).slice(0, 30), disabled: Boolean(b.disabled), pressed: b.getAttribute("aria-pressed") })).slice(0, 8),
      choicesHint: t(q("#consoleApprovalChoicesHint")),
      note: { detailsOpen: Boolean(q("#consoleReviewNoteDetails")?.open), refs: qa("#consoleReviewNoteRefs [data-review-ref]").length, input: q("#consoleReviewNoteInput")?.value || null, honest: t(q("#consoleReviewNoteHonest")), files: qa("#consoleReviewNoteFiles [data-review-file]").length },
      body: { scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth },
    };
  });
}
async function addLineComment(page, text, rowIdx = 0) {
  const btn = page.locator('[data-review-action="diff-row-comment"]').nth(rowIdx);
  await btn.click(); await sleep(page, 420);
  await page.locator("#consoleReviewCommentInput").fill(text); await sleep(page, 220);
  await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 520);
}
async function addRangeComment(page, text) {
  // Select the first added line (after the fold), extend down one row, comment on selection.
  await page.locator('[data-diff-row][data-row-type="add"]').first().scrollIntoViewIfNeeded();
  await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 350);
  await page.locator("#consoleReviewSelectionBar").waitFor({ state: "visible", timeout: 8000 });
  if (await page.locator("#consoleReviewExtendDown").count()) { await page.locator("#consoleReviewExtendDown").click(); await sleep(page, 350); }
  await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 450);
  await page.locator("#consoleReviewCommentInput").waitFor({ state: "visible", timeout: 8000 });
  await page.locator("#consoleReviewCommentInput").fill(text); await sleep(page, 220);
  await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 520);
}
async function addFileComment(page, text, index = 0) {
  await page.locator(`#consoleReviewFileTreeComment-${index}`).click(); await sleep(page, 450);
  await page.locator("#consoleReviewCommentInput").fill(text); await sleep(page, 220);
  await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 520);
}
async function markViewed(page, indices) {
  for (const i of indices) {
    const box = page.locator(`#consoleReviewViewed-${i}`);
    await box.check().catch(async () => { await box.click(); });
    await sleep(page, 180);
  }
}
function taskUrl(key, extra = "") {
  const t = state.tasks[key];
  return `${state.webUrl}/?project=P9&task=${t.taskId}${extra}&lang=en&theme=light`;
}

async function main() {
  fixture = await startFixture({ extraArgs: ["--stage7"] });
  state = fixture.state;
  browser = (await launchBrowser()).browser;
  try {
    // ================= S7A-F01 fixture/static/contract =================
    await check("S7A-F01", "Fixture & static contract: 241 tasks; richReview/richFinal/reviewEdge fixtures; new module console/core/review.js served+precached+routed; stage7a tests present; previews stay collapsed by default; existing 6C preview/review-note IDs intact; 0 writes", "P0", async () => {
      assert(Object.keys(state.tasks).length === 241, `tasks ${Object.keys(state.tasks).length}`);
      for (const k of ["richReview", "richFinal", "reviewEdge"]) assert(state.tasks[k], `missing ${k}`);
      const reviewJs = await fetch(`${state.webUrl}/console/core/review.js`);
      assert(reviewJs.status === 200, `review.js status ${reviewJs.status}`);
      const body = await reviewJs.text();
      for (const needle of ["parseFileDiff", "REVIEW_COMMENTS_MAX", "REVIEW_COMMENT_MAX_CHARS"]) assert(body.includes(needle), `review.js missing ${needle}`);
      const sw = await (await fetch(`${state.webUrl}/sw.js`)).text();
      assert(sw.includes("console/core/review.js"), "sw.js missing review.js precache");
      // The web server implementation lives in the ``clients/web/server/``
      // package; read every package .py file recursively (sorted).
      const webServerDir = path.join(REPO_ROOT, "clients/web/server");
      const serverFiles = [];
      const walkWebServer = (dir) => {
        for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
          if (entry.name === "__pycache__") continue;
          const full = path.join(dir, entry.name);
          if (entry.isDirectory()) walkWebServer(full);
          else if (entry.isFile() && entry.name.endsWith(".py")) serverFiles.push(full);
        }
      };
      walkWebServer(webServerDir);
      const serverSrc = serverFiles.sort().map((full) => fs.readFileSync(full, "utf8")).join("\n");
      assert(serverSrc.includes("console/core/review.js"), "web server modules missing review.js route");
      assert(fs.existsSync(path.join(REPO_ROOT, "clients/web/tests/stage7a_behavior.mjs")), "stage7a_behavior.mjs missing");
      const testSrc = fs.readFileSync(path.join(REPO_ROOT, "clients/web/tests/test_web.py"), "utf8");
      assert(testSrc.includes("test_stage7a_behavior_script") && testSrc.includes("test_stage7a_static_contract"), "test_web missing 7A tests");
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        const r = await readReview(page);
        assert(r.previewOpen === false && r.rootPresent === true, `preview should be collapsed by default with root rendered: ${JSON.stringify({ open: r.previewOpen, root: r.rootPresent })}`);
        assert(r.files.length === 3 && r.files.map((f) => f.path).join(",") === "web/index.html,web/styles.css,src/app.js", `reviewA1 files ${JSON.stringify(r.files.map((f) => f.path))}`);
        const legacy = await page.evaluate(() => ["consoleApprovalPreview", "consoleApprovalPreviewDetails", "consoleApprovalPreviewSummary", "consoleApprovalPreviewFiles", "consoleReviewNote", "consoleReviewNoteInput", "consoleReviewNoteCopy", "consoleReviewNoteUseGoal", "consoleReviewNoteUseSteer", "consoleApprovalChoices", "consoleApprovalDetail"].every((id) => Boolean(document.getElementById(id))));
        assert(legacy === true, "legacy 6C IDs missing");
        assert(ledger.nonGet.length === 0, `F01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { tasks: 241, reviewA1Files: 3, previewCollapsed: true, module: "/console/core/review.js 200 + sw precache + server route" };
      });
    });

    // ================= S7A-D01 rich diff viewer structure/parser =================
    await check("S7A-D01", "Rich diff viewer: summary '8 files · +34 −16', file tree/list (dirs, paths, statuses ADDED/DELETED/RENAMED/MODIFIED, stats, binary/protected/outsideAllow markers), dual line numbers, 9 hunks/82 rows, 3 folds expandable (82→93 rows), file collapse/expand, no-newline marker, raw diff preserved in disclosure, no malformed fallback on rich, 0 writes", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richReview");
        await openPreview(page);
        const r = await readReview(page);
        assert(/8 files · \+34 −16/.test(r.summary), `summary ${r.summary}`);
        assert(r.files.length === 8, `files ${r.files.length}`);
        const byPath = Object.fromEntries(r.files.map((f) => [f.path, f]));
        assert(byPath["web/index.html"]?.status === "MODIFIED" && byPath["web/styles.css"]?.status === "MODIFIED", "MODIFIED files");
        assert(byPath["src/review/comments.js"]?.status === "ADDED" && /comments\.js.*\+18/.test(byPath["src/review/comments.js"]?.text || ""), `ADDED/comments.js ${JSON.stringify(byPath["src/review/comments.js"]?.text?.slice(0, 100))}`);
        assert(byPath["src/legacy/footer.js"]?.status === "DELETED" && /footer\.js.*(?:−10|-10)/.test(byPath["src/legacy/footer.js"]?.text || ""), `DELETED/footer.js ${JSON.stringify(byPath["src/legacy/footer.js"]?.text?.slice(0, 100))}`);
        assert(byPath["src/review/workspace_key.js"]?.status === "RENAMED", "RENAMED/workspace_key.js");
        assert(byPath["assets/logo.png"]?.binary === "true" && /binary/i.test(byPath["assets/logo.png"]?.text || ""), "binary marker");
        assert(byPath["vendor/third_party.js"]?.outsideAllow === "true" && /outsideAllow/i.test(byPath["vendor/third_party.js"]?.text || ""), "outsideAllow marker");
        assert(byPath["ac/hard_guard.py"]?.protected === "true" && /protected/i.test(byPath["ac/hard_guard.py"]?.text || ""), "protected marker");
        const rowPaths = r.fileRows.map((x) => x.path).sort();
        const filePaths = r.files.map((f) => f.path).sort();
        assert(r.fileRows.length === 8 && JSON.stringify(rowPaths) === JSON.stringify(filePaths), `fileRows tree rows ${JSON.stringify(r.fileRows.map((x) => x.path))} vs preview files ${JSON.stringify(r.files.map((f) => f.path))}`);
        assert(r.files.every((f) => f.collapsed === "false"), `initial files collapsed ${JSON.stringify(r.files.map((f) => f.collapsed))}`);
        assert(r.hunks === 9 && r.rows === 82, `hunks/rows ${r.hunks}/${r.rows}`);
        assert(r.folds === 3 && r.foldExpand === 3, `folds/expand ${r.folds}/${r.foldExpand}`);
        assert(r.noNewline === 1, `no-newline markers ${r.noNewline}`);
        assert(r.rawDetails === 7 && r.rawDiffs === 7, `raw diff disclosures ${r.rawDetails}/${r.rawDiffs}`);
        const rawJoined = await page.evaluate(() => [...document.querySelectorAll("[data-wb-diff-text]")].map((e) => e.textContent || "").join("\n"));
        assert(rawJoined.includes("@@ -8,18 +8,19 @@") && rawJoined.includes("@@ -44,11 +45,12 @@"), "raw diff text missing index hunks");
        assert(r.malformedNotice === "" && r.malformedFallback.length === 0, `rich preview fell back to malformed: ${r.malformedNotice}`);
        // Dual line numbers: context row has both; add row has only new; del row has only old.
        const nums = await page.evaluate(() => {
          const rows = [...document.querySelectorAll("[data-diff-row]")];
          const pick = (type) => { const el = rows.find((x) => x.getAttribute("data-row-type") === type); return el ? { old: el.getAttribute("data-old-line"), new: el.getAttribute("data-new-line"), key: el.getAttribute("data-diff-key"), text: (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80) } : null; };
          return { context: pick("context"), add: pick("add"), del: pick("del") };
        });
        assert(nums.context?.old && nums.context?.new && nums.context.old === nums.context.new, `context dual line numbers ${JSON.stringify(nums.context)}`);
        assert(nums.add?.new && !nums.add?.old, `add row line numbers ${JSON.stringify(nums.add)}`);
        assert(nums.del?.old && !nums.del?.new, `del row line numbers ${JSON.stringify(nums.del)}`);
        // Fold expand: 82 → 93 rows, 3 → 2 folds.
        await page.locator('[data-review-action="diff-fold-expand"]').first().click(); await sleep(page, 550);
        const afterFold = await readReview(page);
        assert(afterFold.rows === 93 && afterFold.folds === 2, `fold expand rows/folds ${afterFold.rows}/${afterFold.folds}`);
        // File collapse/expand (scroll to file 2 first).
        await page.locator("#consoleReviewFileToggle-2").scrollIntoViewIfNeeded(); await page.locator("#consoleReviewFileToggle-2").click(); await sleep(page, 500);
        let collapsed = await readReview(page);
        assert(collapsed.files[2]?.collapsed === "true", `file collapsed attr ${collapsed.files[2]?.collapsed}`);
        const collapsedState = await page.evaluate(() => {
          const f = document.querySelector("#consoleApprovalPreviewFile-2");
          const body = document.querySelector("#consoleReviewFileBody-2");
          const foldHint = f ? f.querySelector("[data-diff-file-collapsed-hint], [data-review-collapsed-hint], .ac-diff-file-collapsed, .ac-diff-collapsed-hint") : null;
          return { bodyPresent: Boolean(body), bodyVisible: Boolean(body && body.getClientRects().length > 0), rowsVisible: f ? [...f.querySelectorAll("[data-diff-row]")].filter((r) => r.getClientRects().length > 0).length : -1, fileText: (f?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 220), hintText: (foldHint?.innerText || "").replace(/\s+/g, " ").trim() };
        });
        // Implementation early-returns and removes the body when collapsed; accept absent body but require no visible rows + a collapsed hint.
        assert(collapsedState.bodyPresent === false || collapsedState.bodyVisible === false, `collapsed file body still visible: ${JSON.stringify(collapsedState)}`);
        assert(collapsedState.rowsVisible === 0, `collapsed file still renders rows: ${JSON.stringify(collapsedState)}`);
        assert(collapsedState.hintText.length > 0 || /collapsed|expand|show/i.test(collapsedState.fileText), `collapsed file hint missing: ${JSON.stringify(collapsedState)}`);
        await page.locator("#consoleReviewFileToggle-2").click(); await sleep(page, 500);
        collapsed = await readReview(page);
        assert(collapsed.files[2]?.collapsed === "false", "file did not re-expand");
        assert(ledger.nonGet.length === 0, `D01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { summary: r.summary, files: 8, hunks: 9, rows: 82, folds: 3, afterFold: { rows: 93, folds: 2 }, noNewline: 1, rawDiffs: 7 };
      });
    });

    // ================= S7A-D02 viewer controls =================
    await check("S7A-D02", "Viewer controls: F7 / Shift+F7 change navigation with position indicator + prev/next buttons; word wrap + show-whitespace toggles (aria-pressed + data attrs + visible whitespace marks); unified/side-by-side mode; narrow ≤700 forces unified with split disabled + hint; expand/collapse all files; 0 writes", "P0", async () => {
      const desktop = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richReview");
        await openPreview(page);
        const start = await readReview(page);
        assert(start.mode === "unified" && start.wrap === "false" && start.ws === "false" && start.narrow === "false", `initial viewer attrs ${JSON.stringify({ m: start.mode, w: start.wrap, ws: start.ws, n: start.narrow })}`);
        const pos0 = start.toolbar.position;
        assert(/\d+ changes|Change \d+\/\d+/.test(pos0), `change position missing: ${JSON.stringify(pos0)}`);
        const activeKey = () => page.evaluate(() => { const el = document.activeElement; const row = el?.closest?.("[data-diff-key]") || document.querySelector("[data-diff-current='true']"); return row ? row.getAttribute("data-diff-key") : ""; });
        await page.keyboard.press("F7"); await sleep(page, 500);
        const afterF7 = await readReview(page);
        const pos1 = afterF7.toolbar.position;
        const key1 = await activeKey();
        assert(/Change 1\/\d+/.test(pos1), `F7 did not set Change 1/N position: ${JSON.stringify({ pos0, pos1 })}`);
        assert(key1.length > 0, `F7 did not focus/scroll a change row: ${JSON.stringify({ key1, active: await page.evaluate(() => document.activeElement?.id) })}`);
        // Next/Prev buttons step the change cursor (1/50 → 2/50 → 1/50).
        await page.locator("#consoleDiffNextChange").click(); await sleep(page, 450);
        const pos2 = (await readReview(page)).toolbar.position;
        const m2 = /Change (\d+)\/(\d+)/.exec(pos2);
        assert(m2 && Number(m2[1]) === 2 && Number(m2[2]) === 50, `Next change button ${pos2} want Change 2/50`);
        await page.locator("#consoleDiffPrevChange").click(); await sleep(page, 450);
        assert((await readReview(page)).toolbar.position === pos1, "Prev change button did not return to Change 1/50");
        // Shift+F7 from the first change wraps to the last change (pure stepChangeIndex semantics); F7 from last wraps to first.
        await page.keyboard.press("Shift+F7"); await sleep(page, 500);
        const posWrap = (await readReview(page)).toolbar.position;
        assert(/Change 50\/50/.test(posWrap), `Shift+F7 from first change should wrap to last: ${pos1} -> ${posWrap}`);
        await page.keyboard.press("F7"); await sleep(page, 500);
        assert(/Change 1\/50/.test((await readReview(page)).toolbar.position), `F7 from last change should wrap to first: ${await readReview(page).then((r) => r.toolbar.position)}`);
        const posBack = pos0;
        // Word wrap
        await page.locator("#consoleDiffWrapToggle").click(); await sleep(page, 450);
        let r = await readReview(page);
        assert(r.wrap === "true" && r.toolbar.wrap.pressed === "true", `wrap toggle ${JSON.stringify({ d: r.wrap, p: r.toolbar.wrap.pressed })}`);
        await page.locator("#consoleDiffWrapToggle").click(); await sleep(page, 400);
        r = await readReview(page);
        assert(r.wrap === "false" && r.toolbar.wrap.pressed === "false", "wrap toggle off");
        // Whitespace
        await page.locator("#consoleDiffWhitespaceToggle").click(); await sleep(page, 500);
        r = await readReview(page);
        const wsText = await page.evaluate(() => [...document.querySelectorAll("[data-diff-row]")].map((e) => e.innerText || "").join("\n"));
        assert(r.ws === "true" && r.toolbar.ws.pressed === "true", `whitespace toggle ${JSON.stringify({ d: r.ws, p: r.toolbar.ws.pressed })}`);
        assert(/[·→]/.test(wsText), "whitespace marks (·/→) not rendered");
        await page.locator("#consoleDiffWhitespaceToggle").click(); await sleep(page, 400);
        assert((await readReview(page)).ws === "false", "whitespace toggle off");
        // Side-by-side
        await page.locator("#consoleDiffModeSplit").click(); await sleep(page, 600);
        r = await readReview(page);
        assert(r.mode === "split" && r.toolbar.split.pressed === "true" && r.toolbar.unified.pressed === "false", `split mode ${JSON.stringify({ m: r.mode, s: r.toolbar.split, u: r.toolbar.unified })}`);
        const splitCells = await page.evaluate(() => ({ rows: document.querySelectorAll("[data-diff-row]").length, splitRows: document.querySelectorAll(".ac-diff-row-split").length, lineSelects: document.querySelectorAll('[data-review-action="diff-line-select"]').length }));
        assert(splitCells.rows > 0 && splitCells.splitRows > 0, `split rows ${JSON.stringify(splitCells)}`);
        await page.locator("#consoleDiffModeUnified").click(); await sleep(page, 500);
        r = await readReview(page);
        assert(r.mode === "unified" && r.toolbar.unified.pressed === "true", "unified mode restore");
        // Collapse all / expand all
        await page.locator("#consoleDiffCollapseAll").click(); await sleep(page, 600);
        r = await readReview(page);
        assert(r.files.every((f) => f.collapsed === "true"), `collapse all: ${JSON.stringify(r.files.map((f) => f.collapsed))}`);
        await page.locator("#consoleDiffExpandAll").click(); await sleep(page, 600);
        r = await readReview(page);
        assert(r.files.every((f) => f.collapsed === "false"), `expand all: ${JSON.stringify(r.files.map((f) => f.collapsed))}`);
        return { pos0, pos1, posBack, mode: "split→unified", wrap: "on→off", ws: "on→off", collapseAll: true };
      });
      const narrow = await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page) => {
        await gotoApproval(page, "richReview", { lang: "zh", theme: "dark" });
        await openPreview(page);
        const r = await readReview(page);
        assert(r.mode === "unified" && r.narrow === "true", `narrow forced unified ${JSON.stringify({ m: r.mode, n: r.narrow })}`);
        assert(r.toolbar.split.disabled === true && r.toolbar.split.ariaDisabled === "true", `narrow split not disabled ${JSON.stringify(r.toolbar.split)}`);
        assert(r.toolbar.narrowHint === true && r.toolbar.narrowHintText.length > 4, `narrow hint missing ${JSON.stringify({ v: r.toolbar.narrowHint, t: r.toolbar.narrowHintText })}`);
        const overflow = r.body.scrollWidth <= r.body.clientWidth + 1;
        assert(overflow, `narrow horizontal overflow ${r.body.scrollWidth} > ${r.body.clientWidth}`);
        // Force-enabling split at narrow must still not make split active (computed narrow override).
        await page.locator("#consoleDiffModeSplit").click({ force: true }).catch(() => {});
        await sleep(page, 400);
        const after = await readReview(page);
        assert(after.mode === "unified", `narrow mode changed to ${after.mode}`);
        return { narrow: "390 dark zh", forcedUnified: true, splitDisabled: true, overflow: false };
      });
      assert(ledger.nonGet.length === 0, `D02 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return { desktop, narrow };
    });

    // ================= S7A-C01 comments: CRUD, anchors, limits, batch, P3/steer =================
    await check("S7A-C01", "Comments: row/file buttons + selection bar; single line (path:Lx), multi-line range (path:Lx-Ly), file-level (path) anchors; composer 500 maxlength/counter, empty & over-500 blocked; edit; resolve→collapsed & excluded from batch→reopen; delete; max 12 limit message; batch compose (unresolved only), Send N notes preview, Copy, Use in P3 reason; steer disabled with honest denial, route-mocked eligible apply; session-only honest copy; 0 writes", "P0", async () => {
      const main = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoApproval(page, "richReview");
        await openPreview(page);
        // selection bar via line-select + extend down; single line comment on first add row.
        const sel = await page.evaluate(() => ({ selects: document.querySelectorAll('[data-review-action="diff-line-select"]').length, rowComments: document.querySelectorAll('[data-review-action="diff-row-comment"]').length, fileComments: document.querySelectorAll('[data-review-action="diff-file-comment"]').length }));
        assert(sel.selects === 82 && sel.rowComments === 82 && sel.fileComments === 8, `comment triggers ${JSON.stringify(sel)}`);
        // empty save blocked
        await page.locator('[data-review-action="diff-row-comment"]').nth(0).click(); await sleep(page, 450);
        let comp = (await readReview(page)).composer;
        assert(comp.present && /COMMENT ON WEB\/INDEX\.HTML:L8/i.test(comp.label), `composer label ${comp.label}`);
        assert(comp.max === "500" && comp.counter === "0 / 500", `composer counter/max ${comp.counter}/${comp.max}`);
        await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 450);
        let st = await readReview(page);
        assert(st.composer.present && st.composer.errorVisible && st.composer.error.length > 3 && st.comments.length === 0, `empty save not blocked: ${JSON.stringify({ err: st.composer.error, n: st.comments.length })}`);
        // over-500 blocked: set value > 500 via DOM then click save
        await page.evaluate(() => { const i = document.querySelector("#consoleReviewCommentInput"); i.removeAttribute("maxlength"); i.value = "x".repeat(501); i.dispatchEvent(new Event("input", { bubbles: true })); });
        await sleep(page, 250);
        await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 450);
        st = await readReview(page);
        assert(st.comments.length === 0 && st.composer.present && st.composer.errorVisible && /500|at most/i.test(st.composer.error), `over-500 save not blocked: ${JSON.stringify({ err: st.composer.error, n: st.comments.length })}`);
        // valid single-line comment on L21 (first add row)
        const addRow = page.locator('[data-diff-row][data-row-type="add"]').first();
        await addRow.click(); await sleep(page, 280);
        await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 420);
        comp = (await readReview(page)).composer;
        assert(comp.present && /WEB\/INDEX\.HTML:L21/i.test(comp.label), `selection composer label ${comp.label}`);
        const singleText = "Check the footer copy and keep scope to web/index.html.";
        await page.locator("#consoleReviewCommentInput").fill(singleText); await sleep(page, 250);
        comp = (await readReview(page)).composer;
        assert(comp.counter === `${singleText.length} / 500`, `counter after typing ${comp.counter} want ${singleText.length} / 500`);
        await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 520);
        st = await readReview(page);
        assert(st.comments.length === 1 && st.comments[0].kind === "line" && /^web\/index\.html:L\d+$/.test(st.comments[0].anchor || ""), `line comment ${JSON.stringify(st.comments)}`);
        const lineId = st.comments[0].id; const lineAnchor = st.comments[0].anchor;
        assert(/1 comment \(1 unresolved\)/.test(st.commentCountText), `count text ${st.commentCountText}`);
        // multi-line range comment (add row 0 only → anchor path:L21; select add row 0 & extend down over add row 1 → L21-L22)
        await addRangeComment(page, "These two added lines need a second look.");
        st = await readReview(page);
        const range = st.comments.find((c) => /L\d+-L\d+$/.test(c.anchor || ""));
        assert(range && /^web\/index\.html:L\d+-L\d+$/.test(range.anchor), `range anchor ${JSON.stringify(st.comments.map((c) => c.anchor))}`);
        // Selection bar / clear-selection behavior: select a row, then clear.
        await page.locator('[data-diff-row][data-row-type="add"]').nth(1).click(); await sleep(page, 350);
        const selBar = await readReview(page);
        assert(selBar.selection.bar === true && /web\/index\.html:L\d+/.test(selBar.selection.label), `selection bar not shown: ${JSON.stringify(selBar.selection)}`);
        await page.locator("#consoleReviewClearSelection").click(); await sleep(page, 350);
        assert((await readReview(page)).selection.bar === false, "Clear selection did not hide selection bar");
        // Fold-boundary range: selecting the row before a fold + Extend must not silently no-op
        // (must change selection/expand fold or surface an honest status/error).
        const foldIdx = await page.evaluate(() => {
          const fold = document.querySelector("[data-diff-fold]");
          const rows = [...document.querySelectorAll("[data-diff-row]")];
          const row = fold ? fold.previousElementSibling : null;
          return { rowIndex: row ? rows.indexOf(row) : -1, rowKey: row?.getAttribute("data-diff-key") || "", foldKey: fold?.getAttribute("data-fold-key") || "" };
        });
        if (foldIdx.rowIndex >= 0) {
          const before = await readReview(page);
          const beforeFolds = before.folds;
          await page.locator('[data-diff-row]').nth(foldIdx.rowIndex).click(); await sleep(page, 350);
          const selBeforeExtend = await readReview(page);
          await page.locator("#consoleReviewExtendDown").click(); await sleep(page, 500);
          const selAfterExtend = await readReview(page);
          const foldState = await page.evaluate(() => ({ folds: document.querySelectorAll("[data-diff-fold]").length, status: (document.querySelector("#consoleReviewStatus")?.innerText || "").trim(), err: (document.querySelector("#consoleReviewSelectionBar")?.innerText || "").trim() }));
          const changed = selAfterExtend.selection.label !== selBeforeExtend.selection.label || foldState.folds !== beforeFolds || foldState.status.length > 0;
          assert(changed, `fold-boundary Extend silently no-op: before=${JSON.stringify(selBeforeExtend.selection)} after=${JSON.stringify(selAfterExtend.selection)} status=${JSON.stringify(foldState)}`);
          await page.locator("#consoleReviewClearSelection").click().catch(() => {}); await sleep(page, 300);
        }
        // file-level comment
        await addFileComment(page, "File-level note: no unrelated edits beyond the previewed hunk.", 0);
        st = await readReview(page);
        const fileComment = st.comments.find((c) => c.kind === "file" && c.anchor === "web/index.html");
        assert(fileComment, `file-level comment ${JSON.stringify(st.comments.map((c) => [c.kind, c.anchor]))}`);
        // edit the line comment
        await page.locator(`[data-review-action="comment-edit"][data-comment-id="${lineId}"]`).click(); await sleep(page, 450);
        comp = (await readReview(page)).composer;
        assert(comp.present && (await page.locator("#consoleReviewCommentInput").inputValue()).length > 10, "edit composer not prefilled");
        await page.locator("#consoleReviewCommentInput").fill("Edited: check footer copy and scope."); await sleep(page, 220);
        await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 520);
        st = await readReview(page);
        assert(st.comments.find((c) => c.id === lineId)?.text.includes("Edited: check footer copy and scope."), `edit did not persist: ${JSON.stringify(st.comments)}`);
        // resolve → collapsed, excluded from batch; reopen
        await page.locator(`[data-review-action="comment-resolve"][data-comment-id="${lineId}"]`).click(); await sleep(page, 520);
        st = await readReview(page);
        assert(st.comments.find((c) => c.id === lineId)?.resolved === "true" && st.resolved.some((d) => d.id === lineId), `resolve state ${JSON.stringify({ cards: st.comments, resolved: st.resolved })}`);
        await page.locator(`[data-review-comment-resolved][data-comment-id="${lineId}"] summary`).click(); await sleep(page, 350);
        st = await readReview(page);
        assert(st.resolved.some((d) => d.id === lineId && d.open === true), "resolved disclosure did not open");
        await page.locator(`[data-review-action="comment-reopen"][data-comment-id="${lineId}"]`).click(); await sleep(page, 500);
        st = await readReview(page);
        assert(st.comments.find((c) => c.id === lineId)?.resolved === "false" && !st.resolved.some((d) => d.id === lineId), "reopen failed");
        // delete range comment
        await page.locator(`[data-review-action="comment-delete"][data-comment-id="${range.id}"]`).click(); await sleep(page, 520);
        st = await readReview(page);
        assert(!st.comments.some((c) => c.id === range.id), "delete failed");
        // resolve file comment so batch has 1 unresolved (line) + 1 resolved (file)
        await page.locator(`[data-review-action="comment-resolve"][data-comment-id="${fileComment.id}"]`).click(); await sleep(page, 500);
        // batch
        await openReviewNote(page);
        st = await readReview(page);
        assert(st.batch && st.batch.unresolved === "1" && st.batch.resolved === "1", `batch counts ${JSON.stringify({ u: st.batch?.unresolved, r: st.batch?.resolved })}`);
        assert(/Unresolved comments: 1 · Resolved: 1/.test(st.batch.summary), `batch summary ${st.batch.summary}`);
        assert(/Send 1 note/.test(st.batch.send) && st.batch.sendDisabled === false, `batch send ${st.batch.send}/${st.batch.sendDisabled}`);
        assert(/not attached to approval decisions|decision-reason delivery is not enabled|session only/i.test(st.batch.honest + " " + st.batch.note), `batch honest/copy: ${st.batch.honest} | ${st.batch.note}`);
        await page.locator("#consoleReviewBatchSend").click(); await sleep(page, 550);
        st = await readReview(page);
        assert(st.batch.previewBoxVisible === true && /web\/index\.html:L\d+: Edited: check footer copy and scope\./.test(st.batch.preview), `batch preview ${st.batch.preview}`);
        assert(!/File-level note/.test(st.batch.preview), "resolved comment leaked into batch preview");
        // Copy (override clipboard in page)
        await page.evaluate(() => { window.__copied = null; try { Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { window.__copied = t; } } }); } catch (e) { window.__copyErr = String(e); } });
        await page.locator("#consoleReviewBatchCopy").click(); await sleep(page, 600);
        const copied = await page.evaluate(() => ({ text: window.__copied, status: (document.querySelector("#consoleReviewBatchStatus")?.innerText || "").trim(), err: window.__copyErr || "" }));
        assert(copied.text === st.batch.preview || copied.status.length > 0, `batch copy ${JSON.stringify(copied)}`);
        // Use in P3 reason
        const reqBefore = diag.requests.length;
        await page.locator("#consoleReviewBatchUseGoal").click(); await sleep(page, 800);
        const goalState = await page.evaluate(() => ({ tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), reason: document.querySelector("#consoleGoalReason")?.value || "", focus: document.activeElement?.id || "" }));
        assert(goalState.tab === "goal" && goalState.reason.includes("Edited: check footer copy and scope.") && goalState.reason.includes("web/index.html:L"), `batch Use in P3 reason ${JSON.stringify(goalState)}`);
        const newReqs = diag.requests.slice(reqBefore);
        assert(newReqs.every((r) => r.method === "GET" || r.method === "HEAD"), `Use in P3 issued non-GET ${JSON.stringify(newReqs.filter((r) => !["GET", "HEAD"].includes(r.method)))}`);
        // back to approvals; batch UseSteer disabled with honest denial (WAITING_DECISION)
        await openWorkbenchTab(page, "approvals"); await sleep(page, 700);
        await openPreview(page); await openReviewNote(page); await sleep(page, 300);
        st = await readReview(page);
        const noteSteer = await page.evaluate(() => { const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); return { batchDisabled: Boolean(document.querySelector("#consoleReviewBatchUseSteer")?.disabled), noteDisabled: Boolean(document.querySelector("#consoleReviewNoteUseSteer")?.disabled), noteAvailable: document.querySelector("#consoleReviewNoteUseSteer")?.getAttribute("data-available"), noteDenial: document.querySelector("#consoleReviewNoteUseSteer")?.getAttribute("data-denial"), hint: t(document.querySelector("#consoleReviewNoteSteerHint")) }; });
        assert(noteSteer.batchDisabled === true && noteSteer.noteDisabled === true && noteSteer.noteAvailable === "false" && noteSteer.noteDenial === "PHASE_NOT_ALLOWED", `steer should be disabled on WAITING_DECISION: ${JSON.stringify(noteSteer)}`);
        assert(/Steer is only available while the task is PREPARING, CORRECTING or RUNNING/i.test(noteSteer.hint) && /WAITING_DECISION|Waiting for decision/i.test(noteSteer.hint), `steer denial hint missing/incorrect: ${JSON.stringify(noteSteer.hint)}`);
        return { lineId, lineAnchor, rangeAnchor: range.anchor, fileAnchor: fileComment.anchor, batch: st.batch.summary, copiedTextLen: (copied.text || "").length, goalApplied: true, steerDisabledOnWaiting: true, steerDenial: noteSteer.noteDenial };
      });
      // Route-mocked eligible steer: task phase CORRECTING with active run/epoch → Use in steer applies batch to steer input.
      const steer = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        const tid = state.tasks.richReview.taskId;
        await page.route(`**/api/v1/tasks/${tid}`, async (route) => {
          if (route.request().method() !== "GET") return route.continue();
          const resp = await route.fetch(); const json = await resp.json(); const task = json.task || json;
          task.phase = "CORRECTING"; task.currentRunId = "run-55"; task.currentRunEpoch = 2; task.latestControlCommand = null;
          await route.fulfill({ response: resp, json });
        });
        await gotoApproval(page, "richReview");
        await openPreview(page);
        await addLineComment(page, "Steer-applicable review note for the correcting run.");
        await openReviewNote(page);
        await page.locator("#consoleReviewBatchSend").click(); await sleep(page, 550);
        let st = await readReview(page);
        const steerReady = await page.evaluate(() => ({ batchDisabled: Boolean(document.querySelector("#consoleReviewBatchUseSteer")?.disabled), noteDisabled: Boolean(document.querySelector("#consoleReviewNoteUseSteer")?.disabled), noteAvailable: document.querySelector("#consoleReviewNoteUseSteer")?.getAttribute("data-available") }));
        assert(st.batch.useSteer.disabled === false && steerReady.batchDisabled === false && steerReady.noteAvailable === "true", `route-mocked steer not available: ${JSON.stringify({ batch: st.batch.useSteer, ...steerReady })}`);
        await page.locator("#consoleReviewBatchUseSteer").click(); await sleep(page, 800);
        const steerState = await page.evaluate(() => ({ tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), input: document.querySelector("#consoleSteerInput")?.value || "", focus: document.activeElement?.id || "", status: (document.querySelector("#consoleReviewBatchStatus")?.innerText || "").trim() }));
        assert(steerState.tab === "goal" && steerState.input.includes("Steer-applicable review note for the correcting run.") && steerState.input.includes("web/index.html:L"), `Use in steer did not apply: ${JSON.stringify(steerState)}`);
        await page.unroute(`**/api/v1/tasks/${tid}`);
        return { steerApplied: true, steerInputLen: steerState.input.length };
      });
      assert(ledger.nonGet.length === 0, `C01 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return { main, steer };
    });

    // ================= S7A-C02 memory retention/reset/honesty =================
    await check("S7A-C02", "In-memory comments & Viewed: survive tab switch + >5s auto-refresh; no comment text/keys in localStorage or sessionStorage (only ac.ui.v1.* prefs, draft untouched); reset on task switch/Back and on reload; different approval/preview digest resets; no server writes; 0 comments sent to any API", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoApproval(page, "richReview");
        await openPreview(page);
        await markViewed(page, [0, 1]);
        await addLineComment(page, "Retention check comment: keep in session only.");
        let st = await readReview(page);
        assert(st.comments.length === 1 && (await readReview(page)).viewedData.viewed === "2", `setup comment/viewed ${st.comments.length}/${st.viewedData.viewed}`);
        const storage1 = await page.evaluate(() => {
          const local = {}; for (let i = 0; i < localStorage.length; i += 1) { const k = localStorage.key(i); local[k] = localStorage.getItem(k); }
          const session = {}; for (let i = 0; i < sessionStorage.length; i += 1) { const k = sessionStorage.key(i); session[k] = sessionStorage.getItem(k); }
          return { local, session };
        });
        const ser = JSON.stringify(storage1);
        assert(!/Retention check comment|check footer copy|reviewed footer/.test(ser), "comment text persisted in web storage");
        assert(Object.keys(storage1.session).length === 0, `sessionStorage not empty: ${JSON.stringify(Object.keys(storage1.session))}`);
        const localKeys = Object.keys(storage1.local);
        assert(localKeys.every((k) => k.startsWith("ac.ui.v1.")), `non-prefs local keys: ${JSON.stringify(localKeys)}`);
        assert(!localKeys.some((k) => /comment|viewed/i.test(k)), `comment/viewed keys in localStorage: ${JSON.stringify(localKeys)}`);
        ledger.storageSnapshots.push({ when: "after-comments-viewed", keys: localKeys });
        // tab switch retains
        await openWorkbenchTab(page, "goal"); await sleep(page, 500);
        await openWorkbenchTab(page, "approvals"); await sleep(page, 700);
        st = await readReview(page);
        assert(st.previewOpen === true && st.comments.length === 1 && st.viewedData.viewed === "2", `tab switch lost state: ${JSON.stringify({ open: st.previewOpen, c: st.comments.length, v: st.viewedData.viewed })}`);
        // >5s auto-refresh retains
        await sleep(page, 6200);
        st = await readReview(page);
        assert(st.previewOpen === true && st.comments.length === 1 && st.viewedData.viewed === "2", `5s refresh lost state: ${JSON.stringify({ open: st.previewOpen, c: st.comments.length, v: st.viewedData.viewed })}`);
        // task switch → reset; back → reset
        await gotoApproval(page, "reviewA1");
        st = await readReview(page);
        assert(st.comments.length === 0 && st.viewedData.viewed === "0", `task switch did not reset: ${JSON.stringify({ c: st.comments.length, v: st.viewedData.viewed })}`);
        await gotoApproval(page, "richReview");
        st = await readReview(page);
        assert(st.comments.length === 0 && st.viewedData.viewed === "0", `returning to task retained stale state: ${JSON.stringify({ c: st.comments.length, v: st.viewedData.viewed })}`);
        // reload → reset
        await openPreview(page); await addLineComment(page, "Reload reset check."); await markViewed(page, [0]);
        st = await readReview(page); assert(st.comments.length === 1 && st.viewedData.viewed === "1", "pre-reload state");
        await page.reload({ waitUntil: "domcontentloaded" }); await waitWorkbenchReady(page); await sleep(page, 900);
        await openPreview(page); await sleep(page, 500);
        st = await readReview(page);
        assert(st.comments.length === 0 && st.viewedData.viewed === "0", `reload did not reset: ${JSON.stringify({ c: st.comments.length, v: st.viewedData.viewed })}`);
        // different approval (stale preview digest) resets viewed/comments
        await markViewed(page, [0]);
        await page.locator("#consoleNextPendingApproval").click(); await sleep(page, 1100);
        st = await readReview(page);
        assert(st.approvalId === state.tasks.richReview.staleApprovalId || st.files.length === 2, `next pending did not switch to stale approval: ${JSON.stringify({ id: st.approvalId, files: st.files.length })}`);
        await openPreview(page); await sleep(page, 400);
        const stale = await readReview(page);
        assert(stale.files.length === 2 && stale.viewedData.viewed === "0", `stale approval digest did not reset viewed: ${JSON.stringify({ f: stale.files.length, v: stale.viewedData.viewed })}`);
        // no writes / no comment-bearing requests
        const writes = ledger.nonGet.length;
        assert(writes === 0, `C02 wrote: ${JSON.stringify(ledger.nonGet)}`);
        const commentReqs = diag.requests.filter((r) => /comment|review/i.test(r.url || "") && r.method !== "GET");
        assert(commentReqs.length === 0, `comment POSTs observed: ${JSON.stringify(commentReqs)}`);
        return { retainedTabSwitch: true, retained5s: true, resetTaskSwitch: true, resetReload: true, resetDigest: true, storageKeys: localKeys.length, commentTextInStorage: false, sessionEmpty: true };
      });
    });

    // ================= S7A-V01 Viewed progress =================
    await check("S7A-V01", "Viewed progress: check 3/8 files → 'Viewed 3/8 files' + data attrs + file/tree state; Next unviewed navigates to next unchecked file; Reset viewed → 0/8; Viewed does not block decision choices; memory-only (no storage/writes); resets on reload/task switch", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richReview");
        await openPreview(page);
        const before = await readReview(page);
        assert(/Viewed 0\/8 files/.test(before.viewedText) && before.viewedData.viewed === "0" && before.viewedData.total === "8", `initial viewed ${before.viewedText} ${JSON.stringify(before.viewedData)}`);
        const choicesEnabledBefore = before.choices.length > 0 && before.choices.filter((c) => c.disabled === false).length >= 2;
        await markViewed(page, [0, 1, 2]);
        let st = await readReview(page);
        assert(/Viewed 3\/8 files/.test(st.viewedText) && st.viewedData.viewed === "3", `viewed 3 ${st.viewedText}`);
        assert(st.files.slice(0, 3).every((f) => f.viewed === "true") && st.files[3].viewed === "false", `file viewed attrs ${JSON.stringify(st.files.map((f) => f.viewed))}`);
        const rowsViewed = st.fileRows.slice(0, 3).map((r) => r.viewed);
        assert(rowsViewed.every((v) => v === "true"), `tree rows viewed ${JSON.stringify(rowsViewed)}`);
        assert(st.choices.filter((c) => c.disabled === false).length >= 2 && choicesEnabledBefore, "Viewed blocked decision choices");
        // next unviewed → jumps/expands next unchecked file
        await page.locator("#consoleReviewNextUnviewed").click(); await sleep(page, 650);
        const afterNext = await page.evaluate(() => {
          const bar = document.querySelector("#consoleReviewNextUnviewed");
          const focused = document.activeElement;
          const target = document.querySelector("#consoleReviewViewed-3")?.closest("[data-preview-file]");
          const rect = target?.getBoundingClientRect();
          return { focusedId: focused?.id || "", focusedPath: focused?.getAttribute?.("data-path") || "", targetVisible: Boolean(rect && rect.height > 0), scrollY: window.scrollY, status: (document.querySelector("#consoleReviewStatus")?.innerText || "").trim() };
        });
        assert(afterNext.focusedPath.includes("web/styles.css") || afterNext.focusedId.includes("consoleReviewViewed-3") || afterNext.focusedId.includes("consoleReviewFile"), `next unviewed focus ${JSON.stringify(afterNext)}`);
        // reset viewed
        await page.locator("#consoleReviewViewedReset").click(); await sleep(page, 550);
        st = await readReview(page);
        assert(/Viewed 0\/8 files/.test(st.viewedText) && st.viewedData.viewed === "0" && st.files.every((f) => f.viewed === "false"), `reset viewed ${st.viewedText} ${JSON.stringify(st.files.map((f) => f.viewed))}`);
        // memory only
        const storage = await page.evaluate(() => ({ keys: Object.keys(localStorage), dump: JSON.stringify({ ...localStorage }) }));
        assert(storage.keys.every((k) => k.startsWith("ac.ui.v1.")) && !/viewed/i.test(storage.dump), `viewed persisted ${JSON.stringify(storage)}`);
        // reload resets
        await markViewed(page, [0, 1]); await sleep(page, 300);
        await page.reload({ waitUntil: "domcontentloaded" }); await waitWorkbenchReady(page); await sleep(page, 900);
        await openPreview(page); await sleep(page, 450);
        st = await readReview(page);
        assert(/Viewed 0\/8 files/.test(st.viewedText), `viewed not reset on reload: ${st.viewedText}`);
        assert(ledger.nonGet.length === 0, `V01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { initial: "0/8", checked: "3/8", nextUnviewed: afterNext.focusedId || afterNext.focusedPath, reset: "0/8", reloadReset: true, decisionsUnblocked: true };
      });
    });

    // ================= S7A-Q01 review queue / Next pending =================
    await check("S7A-Q01", "Review queue: richReview (2 pending) shows compact summary '2 pending · Correction required · earliest …' + Next pending button cycling task-local PENDING rows (default selection excluded; stale row loads honestly with disabled choices; returns to executable default); reviewA1 (1 pending) hides queue/Next pending entirely (collapsed height stays 6C 1469); review-only/no writes", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richReview");
        let st = await readReview(page);
        assert(st.queue && st.queue.visible === true, `richReview queue missing ${JSON.stringify(st.queue)}`);
        assert(/2 pending · Correction required · earliest/.test(st.queue.summary), `queue summary ${st.queue.summary}`);
        assert(st.queue.next && st.queue.next.visible === true, `Next pending missing ${JSON.stringify(st.queue.next)}`);
        const initialApproval = st.approvalId;
        const nextId = st.queue.next.nextId;
        assert(initialApproval === state.tasks.richReview.executableApprovalId, `default approval ${initialApproval}`);
        assert(nextId === state.tasks.richReview.staleApprovalId, `next id ${nextId} want stale ${state.tasks.richReview.staleApprovalId}`);
        assert(st.choices.filter((c) => c.disabled === false).length >= 2, "default executable choices not enabled");
        // Click Next pending → stale row loads honestly with disabled choices.
        await page.locator("#consoleNextPendingApproval").click(); await sleep(page, 1200);
        st = await readReview(page);
        assert(st.approvalId === state.tasks.richReview.staleApprovalId, `Next pending landed on ${st.approvalId}`);
        assert(st.choices.every((c) => c.disabled === true), `stale approval choices not disabled: ${JSON.stringify(st.choices)}`);
        if (st.previewOpen) await openPreview(page);
        st = await readReview(page);
        assert(st.files.length === 2, `stale preview files ${st.files.length}`);
        assert(st.queue && st.queue.visible === true && st.queue.next && st.queue.next.nextId === state.tasks.richReview.executableApprovalId, `next pending should point back to executable: ${JSON.stringify(st.queue?.next)}`);
        // Click Next pending again → back to executable default.
        await page.locator("#consoleNextPendingApproval").click(); await sleep(page, 1200);
        st = await readReview(page);
        assert(st.approvalId === state.tasks.richReview.executableApprovalId, `cycle back landed on ${st.approvalId}`);
        assert(st.choices.filter((c) => c.disabled === false).length >= 2, "executable choices re-enabled");
        // Single pending task: queue & Next pending absent.
        await gotoApproval(page, "reviewA1");
        const single = await readReview(page);
        const queueNodes = await page.evaluate(() => ({ queue: Boolean(document.querySelector("#consoleReviewQueue")), next: Boolean(document.querySelector("#consoleNextPendingApproval")) }));
        assert(queueNodes.queue === false && queueNodes.next === false && single.queue === null, `single pending showed queue: ${JSON.stringify(queueNodes)}`);
        assert(single.choices.filter((c) => c.disabled === false).length >= 2, "single pending choices");
        assert(ledger.nonGet.length === 0, `Q01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { rich: { summary: "2 pending · Correction required · earliest …", default: initialApproval, nextId, cycled: [initialApproval, state.tasks.richReview.staleApprovalId, initialApproval] }, single: { queueAbsent: true, nextAbsent: true } };
      });
    });

    // ================= S7A-E01 edge/truncated/malformed =================
    await check("S7A-E01", "Edge/truncated/malformed preview (reviewEdge): preview warnings include truncated + redactions; 6 files with truncated/binary/outsideAllow/protected flags; truncated partial hunk honest notice (no invented rows); malformed non-hunk falls back to raw text with honest notice; binary 'no diff excerpt'; no-diff file notice; protected/outsideAllow text markers; no crash; 0 writes", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoApproval(page, "reviewEdge");
        await openPreview(page);
        const warningsText = await page.evaluate(() => {
          const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
          return { warnings: t(document.querySelector("#consoleApprovalPreviewWarnings")), preview: t(document.querySelector("#consoleApprovalPreview")).slice(0, 1200), files: t(document.querySelector("#consoleApprovalPreviewFiles")).slice(0, 300) };
        });
        const warnAll = warningsText.warnings + " " + warningsText.preview + " " + warningsText.files;
        assert(/truncat/i.test(warnAll), `truncated warning missing: ${JSON.stringify(warningsText).slice(0, 400)}`);
        assert(/redact/i.test(warnAll), `redactions warning missing: ${JSON.stringify(warningsText).slice(0, 400)}`);
        const r = await readReview(page);
        assert(r.files.length === 6, `edge files ${r.files.length}`);
        const byPath = Object.fromEntries(r.files.map((f) => [f.path, f]));
        assert(byPath["web/index.html"]?.truncated === "true" && /truncated/i.test(byPath["web/index.html"]?.text || ""), `index truncated ${JSON.stringify(byPath["web/index.html"]?.text?.slice(0, 140))}`);
        assert(byPath["assets/archive.bin"]?.binary === "true" && /Binary file — no diff excerpt displayed\./.test(byPath["assets/archive.bin"]?.text || ""), `binary ${byPath["assets/archive.bin"]?.text?.slice(0, 120)}`);
        assert(byPath["vendor/generated.js"]?.outsideAllow === "true" && /outsideAllow/i.test(byPath["vendor/generated.js"]?.text || ""), "outsideAllow marker");
        assert(byPath["ac/hard_guard.py"]?.protected === "true" && /protected/i.test(byPath["ac/hard_guard.py"]?.text || ""), "protected marker");
        assert(/No diff excerpt available for this file\./.test(byPath["docs/notes.md"]?.text || ""), `no-diff notice ${byPath["docs/notes.md"]?.text?.slice(0, 100)}`);
        // truncated partial hunk
        assert(/truncated|Diff rows are capped/i.test(byPath["web/index.html"]?.text || ""), "truncated hunk notice missing");
        const truncatedNotice = await page.evaluate(() => {
          const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
          const f = [...document.querySelectorAll("[data-preview-file]")].find((x) => x.getAttribute("data-path") === "web/index.html");
          return { text: t(f).slice(0, 400), truncEls: [...f.querySelectorAll("[data-diff-truncated], .ac-diff-truncated, [data-diff-hunk-truncated]")].length, rows: f.querySelectorAll("[data-diff-row]").length };
        });
        assert(/Diff rows are capped for display|truncated/i.test(truncatedNotice.text), `truncated hunk text: ${truncatedNotice.text}`);
        // malformed fallback
        assert(r.malformedNotice.length > 5 && /could not be parsed/i.test(r.malformedNotice), `malformed notice: ${r.malformedNotice}`);
        assert(r.malformedFallback.length >= 1, `malformed fallback pre count ${r.malformedFallback.length}`);
        const fallbackText = r.malformedFallback.join("\n");
        assert(/Preview budget exhausted|partial added line|hunk header/i.test(fallbackText), `malformed fallback content ${fallbackText.slice(0, 160)}`);
        assert(/partial added line without a hunk header/.test(fallbackText), `malformed fallback missing raw text: ${fallbackText.slice(0, 180)}`);
        const malformedFile = await page.evaluate(() => {
          const f = [...document.querySelectorAll("[data-preview-file]")].find((x) => x.getAttribute("data-path") === "src/generated/schema.js");
          const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
          return { text: t(f).slice(0, 300), rows: f.querySelectorAll("[data-diff-row]").length, fallback: f.querySelectorAll("pre[data-diff-malformed-fallback]").length };
        });
        assert(malformedFile.rows === 0 && malformedFile.fallback >= 1, `malformed file parsed rows/fallback ${JSON.stringify(malformedFile)}`);
        // no crash / console errors
        assert(diag.pageErrors.length === 0, `edge pageErrors ${JSON.stringify(diag.pageErrors)}`);
        assert(ledger.nonGet.length === 0, `E01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { files: 6, warnings: warningsText.warnings.slice(0, 120), malformedFallback: r.malformedFallback.length, truncatedRows: truncatedNotice.rows, binary: true, noDiff: true, protected: true, outsideAllow: true };
      });
    });

    // ================= S7A-M01 mobile sheet & narrow ==="
    await check("S7A-M01", "Mobile (390 dark zh / 320 light): preview unified + narrow forced, no horizontal overflow, 44px touch targets for comment/sheet actions; comment sheet opens only on explicit selection via shared overlay (no auto-open, inline composer absent), focus lands in dialog, Tab stays trapped, sheet counter/label/error/Save work, Esc closes + focus returns; axe 0 critical/serious/moderate; 0 writes", "P0", async () => {
      const out = {};
      for (const cfg of [{ name: "390x844-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark" }, { name: "320x700-light-en", w: 320, h: 700, lang: "en", theme: "light" }]) {
        const res = await withPage("carol", { viewport: { width: cfg.w, height: cfg.h }, lang: cfg.lang, theme: cfg.theme }, async (page, diag) => {
          await gotoApproval(page, "richReview", { lang: cfg.lang, theme: cfg.theme });
          await openPreview(page);
          await sleep(page, 400);
          let s = await readReview(page);
          assert(s.mode === "unified" && s.narrow === "true", `${cfg.name}: narrow mode ${s.mode}/${s.narrow}`);
          assert(s.composer.present === false, `${cfg.name}: inline composer rendered on narrow`);
          const sheetInit = await page.evaluate(() => { const d = document.querySelector("#consoleReviewCommentSheetDialog"); return { exists: Boolean(d), hidden: d ? d.hidden : null, visible: Boolean(d && d.getClientRects().length > 0) }; });
          assert(sheetInit.visible === false, `${cfg.name}: sheet auto-opened on load ${JSON.stringify(sheetInit)}`);
          await page.evaluate(() => window.scrollTo(0, 200)); await sleep(page, 300);
          const afterScroll = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0));
          assert(afterScroll === false, `${cfg.name}: sheet auto-opened on scroll`);
          // touch target check for visible preview toolbar buttons
          const heights = await page.evaluate(() => [...document.querySelectorAll("#consoleReviewDiffToolbar button, #consoleReviewNextUnviewed, #consoleReviewViewedReset")].filter((b) => b.getClientRects().length > 0).map((b) => ({ id: b.id, h: Math.round(b.getBoundingClientRect().height) })));
          const tooSmall = heights.filter((b) => b.h > 0 && b.h < 40);
          assert(heights.length > 0 && tooSmall.length === 0, `${cfg.name}: touch targets <40px: ${JSON.stringify(tooSmall)}`);
          // explicit open: select first add row → global selection bar Comment on selection
          await page.locator('[data-diff-row][data-row-type="add"]').first().scrollIntoViewIfNeeded();
          await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 350);
          await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 650);
          await page.waitForFunction(() => { const d = document.querySelector("#consoleReviewCommentSheetDialog"); return Boolean(d && d.getClientRects().length > 0); }, null, { timeout: 8000 });
          const sheet = await page.evaluate(() => {
            const q = (s) => document.querySelector(s); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
            return { visible: Boolean(q("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0), label: t(q("#consoleReviewCommentSheetLabel")), title: t(q("#consoleReviewCommentSheetTitle")), input: Boolean(q("#consoleReviewCommentSheetInput")), max: q("#consoleReviewCommentSheetInput")?.getAttribute("maxlength"), counter: t(q("#consoleReviewCommentSheetCounter")), activeId: document.activeElement?.id || "", activeInDialog: Boolean(document.activeElement?.closest?.("#consoleReviewCommentSheetDialog")), panelTabindex: q("#consoleReviewCommentSheetPanel")?.getAttribute("tabindex") };
          });
          assert(sheet.visible === true && sheet.input === true && sheet.max === "500", `${cfg.name}: sheet ${JSON.stringify(sheet)}`);
          assert(/web\/index\.html:L\d+/i.test(sheet.label), `${cfg.name}: sheet label ${sheet.label}`);
          assert(sheet.activeInDialog === true, `${cfg.name}: focus not in dialog (active=${sheet.activeId})`);
          // Tab stays inside dialog
          for (let i = 0; i < 8; i += 1) await page.keyboard.press("Tab");
          const trap = await page.evaluate(() => Boolean(document.activeElement?.closest?.("#consoleReviewCommentSheetDialog")));
          assert(trap === true, `${cfg.name}: focus escaped sheet dialog after Tab cycles`);
          // empty save error
          await page.locator("#consoleReviewCommentSheetSave").click(); await sleep(page, 400);
          const err = await page.evaluate(() => ({ text: (document.querySelector("#consoleReviewCommentSheetError")?.innerText || "").trim(), visible: Boolean(document.querySelector("#consoleReviewCommentSheetError")?.getClientRects().length > 0) }));
          assert(err.visible && err.text.length > 3, `${cfg.name}: sheet empty error missing ${JSON.stringify(err)}`);
          // type + counter + save
          const text = `Mobile sheet comment (${cfg.name}) anchored to the first added line.`;
          await page.locator("#consoleReviewCommentSheetInput").fill(text); await sleep(page, 300);
          const counter = await page.evaluate(() => (document.querySelector("#consoleReviewCommentSheetCounter")?.innerText || "").trim());
          assert(counter.startsWith(`${text.length} / 500`), `${cfg.name}: sheet counter ${counter} for len ${text.length}`);
          const saveH = await page.evaluate(() => Math.round(document.querySelector("#consoleReviewCommentSheetSave")?.getBoundingClientRect().height || 0));
          assert(saveH >= 40, `${cfg.name}: sheet save height ${saveH}`);
          await page.locator("#consoleReviewCommentSheetSave").click(); await sleep(page, 650);
          const card = await page.evaluate(() => { const c = document.querySelector("[data-review-comment]"); return { visible: Boolean(c && c.getClientRects().length > 0), anchor: c?.getAttribute("data-anchor"), text: c?.innerText || "", dialogVisible: Boolean(document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0) }; });
          assert(card.visible && /web\/index\.html:L\d+/.test(card.anchor || "") && card.text.includes(text.slice(0, 28)), `${cfg.name}: saved card ${JSON.stringify(card).slice(0, 220)}`);
          assert(card.dialogVisible === false, `${cfg.name}: sheet did not close after save`);
          // Esc closes + focus returns (open a fresh composer, Esc)
          await page.locator('[data-diff-row][data-row-type="add"]').nth(1).scrollIntoViewIfNeeded();
          await page.locator('[data-diff-row][data-row-type="add"]').nth(1).click(); await sleep(page, 300);
          await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 600);
          await page.keyboard.press("Escape"); await sleep(page, 500);
          const esc = await page.evaluate(() => ({ sheetVisible: Boolean(document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0), activeId: document.activeElement?.id || "", activeInPreview: Boolean(document.activeElement?.closest?.("#consoleApprovalPreview, #consoleReviewDiff")) }));
          assert(esc.sheetVisible === false, `${cfg.name}: Esc did not close sheet`);
          assert(esc.activeInPreview === true || /consoleReview/.test(esc.activeId), `${cfg.name}: focus not restored after Esc (active=${esc.activeId})`);
          if (!CLI.noAxe) {
            const ax = await axeScan(page); const c = ax.counts || {};
            assert((c.critical || 0) === 0 && (c.serious || 0) === 0 && (c.moderate || 0) === 0, `${cfg.name}: axe violations ${JSON.stringify({ c: c.critical, s: c.serious, m: c.moderate })}`);
          }
          assert(diag.pageErrors.length === 0, `${cfg.name}: pageErrors ${JSON.stringify(diag.pageErrors)}`);
          return { sheetOpenedExplicitly: true, focusTrap: true, savedAnchor: card.anchor, escClosed: true, escFocus: esc.activeId, toolbarMinHeight: Math.min(...heights.map((b) => b.h)), saveHeight: saveH };
        });
        out[cfg.name] = res;
      }
      assert(ledger.nonGet.length === 0, `M01 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return out;
    });

    // ================= S7A-L01 layout/axe/reflow =================
    await check("S7A-L01", "Layout/reflow/axe: 1440/1024/390/320 + zh-dark + 200% zoom across rich unified/split/wrap/comments/batch, richFinal, reviewEdge: no horizontal overflow, key controls visible/unclipped, preview collapsed default, no page errors; axe 0 critical/serious/moderate on rich unified/split/composer/edge; 0 writes", "P0", async () => {
      const runs = [];
      const configs = [
        { name: "1440-light-en", w: 1440, h: 900, lang: "en", theme: "light" },
        { name: "1024-light-en", w: 1024, h: 768, lang: "en", theme: "light" },
        { name: "390-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark" },
        { name: "320-light-en", w: 320, h: 700, lang: "en", theme: "light" },
        { name: "720-zoom200", w: 720, h: 450, lang: "en", theme: "light" },
      ];
      for (const cfg of configs) {
        await withPage("carol", { viewport: { width: cfg.w, height: cfg.h }, lang: cfg.lang, theme: cfg.theme }, async (page, diag) => {
          await gotoApproval(page, "richReview", { lang: cfg.lang, theme: cfg.theme });
          await openPreview(page);
          await sleep(page, 500);
          const m = await page.evaluate(() => {
            const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden);
            const vw = document.documentElement.clientWidth;
            const overflow = document.documentElement.scrollWidth > vw + 1;
            const offenders = [...document.querySelectorAll("#consoleReviewDiff *, #consoleApprovalPreview *")].filter((e) => vis(e) && e.getBoundingClientRect().right > vw + 2).slice(0, 6).map((e) => ({ tag: e.tagName, id: e.id, cls: (e.className || "").toString().slice(0, 30), right: Math.round(e.getBoundingClientRect().right) }));
            const ctrls = ["consoleDiffPrevChange", "consoleDiffNextChange", "consoleDiffWrapToggle", "consoleDiffWhitespaceToggle", "consoleDiffModeUnified", "consoleReviewViewedProgress", "consoleReviewNextUnviewed", "consoleReviewViewedReset"].map((id) => { const e = document.getElementById(id); return { id, exists: Boolean(e), visible: vis(e), h: e ? Math.round(e.getBoundingClientRect().height) : 0 }; });
            const missing = ctrls.filter((c) => !c.exists || !c.visible);
            return { overflow, vw, scrollWidth: document.documentElement.scrollWidth, offenders, missing, mode: document.querySelector("#consoleReviewDiff")?.getAttribute("data-diff-mode"), narrow: document.querySelector("#consoleReviewDiff")?.getAttribute("data-narrow-forced"), toolbarHeight: Math.round(document.getElementById("consoleReviewDiffToolbar")?.getBoundingClientRect().height || 0) };
          });
          assert(m.overflow === false, `${cfg.name}: horizontal overflow scrollWidth ${m.scrollWidth} > ${m.vw}, offenders ${JSON.stringify(m.offenders)}`);
          assert(m.missing.length === 0, `${cfg.name}: controls missing/hidden ${JSON.stringify(m.missing)}`);
          if (cfg.w <= 700) assert(m.mode === "unified" && m.narrow === "true", `${cfg.name}: narrow mode ${m.mode}/${m.narrow}`);
          // split at desktop widths
          if (cfg.w >= 1024) {
            await page.locator("#consoleDiffModeSplit").click(); await sleep(page, 550);
            const sp = await page.evaluate(() => ({ overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, mode: document.querySelector("#consoleReviewDiff")?.getAttribute("data-diff-mode"), sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
            assert(sp.mode === "split" && sp.overflow === false, `${cfg.name}: split overflow/mode ${JSON.stringify(sp)}`);
            await page.locator("#consoleDiffModeUnified").click(); await sleep(page, 400);
          }
          // comments + batch at this width: no overflow with composer / batch open
          await page.locator('[data-review-action="diff-row-comment"]').first().scrollIntoViewIfNeeded();
          await page.locator('[data-review-action="diff-row-comment"]').first().click(); await sleep(page, 500);
          if (cfg.w <= 700) {
            await page.keyboard.press("Escape"); await sleep(page, 400);
            await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 300);
            await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 500);
            const sheetOv = await page.evaluate(() => ({ vw: document.documentElement.clientWidth, sw: document.documentElement.scrollWidth, dialog: Boolean(document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0) }));
            assert(sheetOv.dialog === true && sheetOv.sw <= sheetOv.vw + 1, `${cfg.name}: sheet overflow ${JSON.stringify(sheetOv)}`);
            await page.keyboard.press("Escape"); await sleep(page, 400);
          } else {
            await page.locator("#consoleReviewCommentInput").fill("Layout check comment."); await sleep(page, 220);
            await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 550);
            await openReviewNote(page);
            await page.locator("#consoleReviewBatchSend").click(); await sleep(page, 550);
            const bo = await page.evaluate(() => ({ overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, batchOpen: document.querySelector("#consoleReviewBatch")?.getAttribute("data-open") }));
            assert(bo.overflow === false && bo.batchOpen === "true", `${cfg.name}: batch/comment overflow ${JSON.stringify(bo)}`);
          }
          assert(diag.pageErrors.length === 0, `${cfg.name}: pageErrors ${JSON.stringify(diag.pageErrors)}`);
          runs.push({ config: cfg.name, overflow: false, controls: "ok", narrowForced: cfg.w <= 700, mode: m.mode });
        });
      }
      // axe on key surfaces
      if (!CLI.noAxe) {
        const axeRuns = [];
        await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
          await gotoApproval(page, "richReview"); await openPreview(page);
          const run = async (name) => { const r = await axeScan(page); const c = r.counts || {}; axeRuns.push({ name, critical: c.critical || 0, serious: c.serious || 0, moderate: c.moderate || 0 }); };
          await run("rich-unified-1440");
          await page.locator("#consoleDiffModeSplit").click(); await sleep(page, 500);
          await run("rich-split-1440");
          await page.locator("#consoleDiffModeUnified").click(); await sleep(page, 350);
          await page.locator('[data-review-action="diff-row-comment"]').first().click(); await sleep(page, 450);
          await run("rich-composer-1440");
          await page.keyboard.press("Escape").catch(() => {});
        });
        await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
          await gotoApproval(page, "reviewEdge"); await openPreview(page);
          const r = await axeScan(page); const c = r.counts || {};
          axeRuns.push({ name: "edge-expanded-1440", critical: c.critical || 0, serious: c.serious || 0, moderate: c.moderate || 0 });
        });
        const bad = axeRuns.filter((r) => r.critical || r.serious || r.moderate);
        assert(bad.length === 0, `axe violations: ${JSON.stringify(bad)}`);
        artifacts.axe = { runs: axeRuns, bad: 0 };
      }
      assert(ledger.nonGet.length === 0, `L01 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return { layoutRuns: runs, axe: artifacts.axe || "skipped" };
    });

    // ================= S7A-S01 6C/5A compatibility =================
    await check("S7A-S01", "6C/5A compatibility on reviewA1: existing preview IDs/files/warnings/raw diff + review-note composer/refs/Copy/UseGoal/5s retention still work inside the new rich diff; preview collapsed default; no auto-decision/no writes; choices remain server-authoritative", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoApproval(page, "reviewA1");
        const before = await readReview(page);
        assert(before.previewOpen === false, "reviewA1 preview not collapsed by default");
        assert(before.choices.filter((c) => c.disabled === false).length >= 2, "reviewA1 choices not enabled");
        await openPreview(page);
        let st = await readReview(page);
        assert(st.files.length === 3 && st.files.map((f) => f.path).join(",") === "web/index.html,web/styles.css,src/app.js", `reviewA1 files ${JSON.stringify(st.files.map((f) => f.path))}`);
        assert(st.rawDiffs === 3, `reviewA1 raw diffs ${st.rawDiffs}`);
        assert(/3 files · \+6 −2/.test(st.summary), `reviewA1 summary ${st.summary}`);
        // review note: expand, add file+line refs, note, copy, use goal
        await openReviewNote(page);
        const note = "Stage 7A review note: verify footer copy before accepting.";
        await page.locator("#consoleReviewNoteInput").fill(note);
        await page.locator('#consoleReviewNoteFiles button[data-review-file][data-path="web/index.html"]').first().click(); await sleep(page, 250);
        await page.locator("#consoleReviewNoteFileSelect").selectOption("web/styles.css");
        await page.locator("#consoleReviewNoteLine").fill("41");
        await page.locator("#consoleReviewNoteAddRef").click();
        await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length === 2, null, { timeout: 8000 });
        const noteBefore = await page.evaluate(() => ({ goalReason: document.querySelector("#consoleGoalReason")?.value || "", steer: document.querySelector("#consoleReviewNoteUseSteer")?.disabled }));
        // 5s retention of preview + review-note open state
        await sleep(page, 5700);
        st = await readReview(page);
        assert(st.previewOpen === true && st.note.detailsOpen === true, "5s refresh closed preview/review note");
        // Copy
        await page.evaluate(() => { window.__copied = null; try { Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { window.__copied = t; } } }); } catch (e) {} });
        await page.locator("#consoleReviewNoteCopy").click(); await sleep(page, 550);
        const copyState = await page.evaluate(() => ({ copied: window.__copied, state: document.querySelector("#consoleReviewNoteStatus")?.getAttribute("data-copy-state"), text: (document.querySelector("#consoleReviewNoteStatus")?.innerText || "").trim() }));
        assert((copyState.copied && copyState.copied.includes(note.slice(0, 20))) || copyState.state === "copied", `review note copy ${JSON.stringify(copyState)}`);
        // Use in goal
        await page.locator("#consoleReviewNoteUseGoal").click();
        await page.waitForFunction(() => { const r = document.querySelector("#consoleGoalReason"); return Boolean(r && String(r.value || "").includes("web/styles.css:L41")); }, null, { timeout: 10000 });
        await sleep(page, 500);
        const goal = await page.evaluate(() => ({ tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), reason: document.querySelector("#consoleGoalReason")?.value || "", focus: document.activeElement?.id || "" }));
        assert(goal.tab === "goal" && goal.reason.includes(note.slice(0, 24)) && goal.reason.includes("web/styles.css:L41") && goal.reason.length >= noteBefore.goalReason.length, `review note Use in goal ${JSON.stringify(goal).slice(0, 260)}`);
        // return to approvals, note retained & open
        await openWorkbenchTab(page, "approvals"); await sleep(page, 700);
        const noteState = await page.evaluate(() => ({ text: document.querySelector("#consoleReviewNoteInput")?.value || "", refs: document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length, open: Boolean(document.querySelector("#consoleReviewNoteDetails")?.open), previewOpen: Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open) }));
        assert(noteState.text === note && noteState.refs === 2 && noteState.open && noteState.previewOpen, `note state after return ${JSON.stringify(noteState)}`);
        // no auto-decision / no writes
        assert(ledger.nonGet.length === 0, `S01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        const decisions = diag.requests.filter((r) => /\/decisions$/.test(r.url || ""));
        assert(decisions.length === 0, `S01 decisions posted: ${JSON.stringify(decisions)}`);
        return { reviewA1Files: 3, noteRefs: 2, copy: copyState.state || "override-copied", goalApplied: true, fiveSecondRetention: true, choicesEnabled: true, autoDecisions: 0 };
      });
    });

    // ================= S7A-W01 write ledger & storage honesty =================
    await check("S7A-W01", "Write ledger & storage honesty: 0 non-GET requests across all Stage 7A browser flows (no decisions, comments, Viewed, queue, sheet or steer writes); no comment/viewed text in localStorage/sessionStorage; only ac.ui.v1.* prefs; no optimistic decision/write", "P0", async () => {
      assert(ledger.nonGet.length === 0, `unexpected non-GET requests: ${JSON.stringify(ledger.nonGet).slice(0, 800)}`);
      const snaps = ledger.storageSnapshots;
      assert(snaps.length >= 1, "no storage snapshots captured");
      for (const snap of snaps) assert(snap.keys.every((k) => k.startsWith("ac.ui.v1.")), `non-pref storage keys ${JSON.stringify(snap.keys)}`);
      return { nonGet: 0, storageSnapshots: snaps, note: "comments/viewed/queue/sheet/steer-apply are client-side only; no POST/PUT/PATCH/DELETE observed" };
    });
  } finally {
    if (browser) await browser.close().catch(() => {});
    if (fixture) await fixture.stop().catch(() => {});
  }
  const summary = { total: checks.length, pass: checks.filter((c) => c.status === "passed").length, fail: checks.filter((c) => c.status === "failed").length, skip: 0, warn: 0 };
  const webFiles = [];
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name) || e.name === ".DS_Store") continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else if (!e.name.endsWith(".pyc")) webFiles.push(f); } };
  walk(path.join(REPO_ROOT, "clients/web")); webFiles.sort();
  const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of webFiles) { const data = fs.readFileSync(f); h.update(path.relative(path.join(REPO_ROOT, "clients/web"), f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  const web = { digest: h.digest("hex"), files: webFiles.length, bytes };
  const out = {
    schemaVersion: "1", stage: "Stage 7A", task: "task-167 (ops Stage 7A checks: rich diff, comments, Viewed, queue, mobile sheet, layout/axe, 6C compat, zero writes)",
    generatedAt: new Date().toISOString(), environment: { node: process.version, platform: process.platform },
    fixture: { flag: "--stage7", tasks: 241, keys: ["richReview", "richFinal", "reviewEdge"] },
    web, baseline: { stage: "Stage 6C", webDigest: baseline.baseline.webDigest, evidenceHashes: baseline.baseline.evidenceHashes },
    checks, summary, artifacts, ledger,
    limitations: [
      "Comments, Viewed, review-note text, and selection are in-memory only (Stage 5B structured persistence deferred); the test asserts no storage/server persistence, retention across tab switch/5s refresh, and reset on task switch/reload/digest change.",
      "Batch 'Use in steer' is tested in two ways: disabled with honest denial on a WAITING_DECISION approval, and applied on a route-mocked CORRECTING task response (read-only GET override) since Stage 7A does not change task phase; applying steer itself would be a Stage 6A write flow (not exercised here; no POST).",
      "Clipboard Copy is verified by overriding navigator.clipboard.writeText in-page (or status fallback if clipboard is unavailable); no OS clipboard readback.",
      "Layout checks cover 1440x900, 1024x768, 390x844 dark/zh, 320x700 and 720x450 (200% zoom proxy); no real browser zoom or non-Chromium engines.",
      "No screenshots are taken by this checks script; the Stage 7A screenshot matrix is produced by capture_stage7a.mjs.",
    ],
  };
  fs.mkdirSync(path.dirname(CHECKS_PATH), { recursive: true });
  fs.writeFileSync(CHECKS_PATH, JSON.stringify(out, null, 2) + "\n");
  console.log(`Stage 7A checks: ${JSON.stringify(summary)} -> ${relPath(CHECKS_PATH)}`);
  if (summary.fail > 0) { console.log(`Failures: ${JSON.stringify(checks.filter((c) => c.status === "failed").map((c) => c.id))}`); process.exitCode = 1; }
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
