#!/usr/bin/env node
/*
 * Stage 7A metrics (task-167): default Overview / Approvals collapsed heights vs frozen Stage 6C,
 * preview expanded heights (richReview / richFinal / reviewEdge), comments/Viewed in-memory state,
 * axe-core critical/serious/moderate = 0, zero page writes, storage honesty.
 *
 * Read-only to the app (dialog/preview interactions only; no decision POSTs). Writes
 * evidence/ui/stage7a/metrics.json. Usage: node quality/ui/metrics_stage7a.mjs [--no-assert]
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, assert, axeScan, launchBrowser, openActorPage, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const EV = path.join(REPO_ROOT, ".artifacts/ui/stage7a");
fs.mkdirSync(EV, { recursive: true });
const baseline = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage7a.json"), "utf8"));
const NO_ASSERT = process.argv.includes("--no-assert");
const out = { schemaVersion: "1", stage: "Stage 7A", task: "task-167 (metrics vs frozen Stage 6C b846b1dc)", generatedAt: new Date().toISOString(), web: null, baseline: baseline.baseline, targets: {}, assertions: [], pass: true };
function webDigest() {
  const base = path.join(REPO_ROOT, "clients/web");
  const files = []; const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name) || e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else files.push(f); } };
  walk(base); files.sort();
  const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); h.update(path.relative(base, f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
}
const wd = webDigest();
out.web = { digest: wd.digest, files: wd.files, bytes: wd.bytes, frozenAt: baseline.frozenWeb?.frozenAt || null, expectedDigest: baseline.frozenWeb?.digest || null };

const fixture = await startFixture({ extraArgs: ["--stage7"] });
const state = fixture.state;
const { browser } = await launchBrowser();
const requests = [];
const heights = {};
async function pageFor(actor) {
  const { context, page } = await openActorPage(browser, state, actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
  page.on("request", (r) => { if (!["GET", "HEAD", "OPTIONS"].includes(r.method())) requests.push({ method: r.method(), url: r.url() }); });
  return { context, page };
}
async function stableHeight(page) {
  let last = -1; const started = Date.now();
  while (Date.now() - started < 3500) {
    const h = await page.evaluate(() => document.documentElement.scrollHeight);
    if (h === last) return h;
    last = h; await page.waitForTimeout(220);
  }
  return last;
}
async function gotoTask(page, key, { approval = false, tab = "overview" } = {}) {
  const t = state.tasks[key];
  await page.goto(urlFor(state, { project: "P9", task: t.taskId, ...(approval ? { approval: t.approvalId } : {}), lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
  await waitWorkbenchReady(page);
  if (tab !== "overview") await openWorkbenchTab(page, tab);
  await page.waitForTimeout(850);
}
async function expandPreview(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open));
  if (!open) { await page.locator("#consoleApprovalPreviewSummary").click(); await page.waitForTimeout(850); }
}
async function expandReviewNote(page) {
  const open = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewNoteDetails")?.open));
  if (!open && (await page.locator("#consoleReviewNoteSummary").count())) { await page.locator("#consoleReviewNoteSummary").click(); await page.waitForTimeout(650); }
}
async function readPreview(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s); const qa = (s) => [...document.querySelectorAll(s)]; const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
    return {
      previewOpen: Boolean(q("#consoleApprovalPreviewDetails")?.open),
      root: Boolean(q("#consoleReviewDiff")),
      summary: t(q("#consoleReviewDiffSummary")),
      viewedProgress: t(q("#consoleReviewViewedProgress")),
      commentCount: t(q("#consoleReviewCommentCount")),
      files: qa("[data-preview-file]").length,
      fileRows: qa("[data-review-file-row]").length,
      rows: qa("[data-diff-row]").length,
      hunks: qa("[data-diff-hunk]").length,
      folds: qa("[data-diff-fold]").length,
      comments: qa("[data-review-comment]").map((c) => ({ id: c.getAttribute("data-comment-id"), anchor: c.getAttribute("data-anchor"), kind: c.getAttribute("data-kind"), resolved: c.getAttribute("data-resolved") })),
      resolved: qa("[data-review-comment-resolved]").length,
      batch: { send: t(q("#consoleReviewBatchSend")), summary: t(q("#consoleReviewBatchSummary")), preview: t(q("#consoleReviewBatchPreview")).slice(0, 240), honest: t(q("#consoleReviewBatchHonest")).slice(0, 160), note: t(q("#consoleReviewBatchNote")).slice(0, 140) },
      queue: q("#consoleReviewQueue") ? { visible: Boolean(q("#consoleReviewQueue").getClientRects().length), text: t(q("#consoleReviewQueueSummary")) } : null,
      nextPending: Boolean(q("#consoleNextPendingApproval")?.getClientRects().length),
      legacyIds: ["consoleApprovalPreview", "consoleApprovalPreviewDetails", "consoleApprovalPreviewSummary", "consoleApprovalPreviewFiles", "consoleReviewNote", "consoleReviewNoteInput", "consoleReviewNoteCopy", "consoleReviewNoteUseGoal", "consoleReviewNoteUseSteer"].every((id) => Boolean(document.getElementById(id))),
    };
  });
}
try {
  // ---- 1) default heights: Overview & Approvals collapsed (creator/reviewer actors matching Stage 6C baseline) ----
  for (const [key, actor, label] of [["reviewA1", "carol", "a1"], ["p3Holding", "alice", "holding"], ["s4Run01", "carol", "running"], ["done", "carol", "done"], ["bulk001", "carol", "queued"]]) {
    const { context, page } = await pageFor(actor);
    try { await gotoTask(page, key, { tab: "overview" }); heights[`overview_${label}`] = await stableHeight(page); } finally { await context.close(); }
  }
  {
    const { context, page } = await pageFor("carol");
    try {
      await gotoTask(page, "reviewA1", { tab: "approvals" });
      heights.approvals_collapsed_a1 = await stableHeight(page);
      heights.approvals_collapsed_a1_queue = await page.evaluate(() => Boolean(document.querySelector("#consoleReviewQueue")?.getClientRects().length));
      await expandPreview(page);
      heights.approvals_expanded_a1 = await stableHeight(page);
    } finally { await context.close(); }
  }
  {
    const { context, page } = await pageFor("carol");
    try { await gotoTask(page, "s4Run01", { tab: "approvals" }); heights.approvals_empty = await stableHeight(page); } finally { await context.close(); }
  }
  // ---- 2) rich preview: collapsed/expanded heights, summary, comments + viewed state, batch ----
  {
    const { context, page } = await pageFor("carol");
    try {
      await gotoTask(page, "richReview", { approval: true, tab: "approvals" });
      heights.richReview_collapsed = await stableHeight(page);
      const before = await readPreview(page);
      assert(before.previewOpen === false && before.root === true, `rich preview should start collapsed with root rendered: ${JSON.stringify({ open: before.previewOpen, root: before.root })}`);
      await expandPreview(page);
      heights.richReview_expanded = await stableHeight(page);
      const expanded = await readPreview(page);
      // Viewed: mark files 0,1,2
      for (const i of [0, 1, 2]) { await page.locator(`#consoleReviewViewed-${i}`).check().catch(async () => { await page.locator(`#consoleReviewViewed-${i}`).click(); }); await page.waitForTimeout(180); }
      // Line comment on first changed row via selection + Comment on selection
      await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await page.waitForTimeout(300);
      await page.locator("#consoleReviewCommentSelected").click(); await page.waitForTimeout(350);
      await page.locator("#consoleReviewCommentInput").fill("Check the footer copy and keep scope to web/index.html.");
      await page.waitForTimeout(200);
      await page.locator("#consoleReviewCommentSave").click(); await page.waitForTimeout(450);
      // Multi-line range comment: select first add row, extend down, comment
      await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await page.waitForTimeout(250);
      if (await page.locator("#consoleReviewExtendDown").count()) { await page.locator("#consoleReviewExtendDown").click(); await page.waitForTimeout(250); }
      await page.locator("#consoleReviewCommentSelected").click(); await page.waitForTimeout(350);
      await page.locator("#consoleReviewCommentInput").fill("Second line also needs the reviewed footer text.");
      await page.waitForTimeout(200);
      await page.locator("#consoleReviewCommentSave").click(); await page.waitForTimeout(450);
      // Open batch (Send N notes) — batch lives inside the review-note disclosure.
      await expandReviewNote(page);
      if (await page.locator("#consoleReviewBatchSend").count()) { await page.locator("#consoleReviewBatchSend").click(); await page.waitForTimeout(500); }
      heights.richReview_expanded_comments = await stableHeight(page);
      const withComments = await readPreview(page);
      const storage = await page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage).sort(), dump: JSON.stringify({ ...localStorage }) }));
      out.richPreview = {
        before: { open: before.previewOpen, summary: before.summary, files: before.files, rows: before.rows, hunks: before.hunks, folds: before.folds },
        expanded: { summary: expanded.summary, viewedProgress: expanded.viewedProgress, commentCount: expanded.commentCount, files: expanded.files, rows: expanded.rows, hunks: expanded.hunks, folds: expanded.folds },
        withComments: { summary: withComments.summary, viewedProgress: withComments.viewedProgress, commentCount: withComments.commentCount, comments: withComments.comments, batch: withComments.batch, queue: withComments.queue, nextPending: withComments.nextPending, legacyIds: withComments.legacyIds },
        storage,
      };
    } finally { await context.close(); }
  }
  // ---- 3) richFinal / reviewEdge expanded heights ----
  for (const [key, actor, label] of [["richFinal", "alice", "richFinal"], ["reviewEdge", "carol", "reviewEdge"]]) {
    const { context, page } = await pageFor(actor);
    try {
      await gotoTask(page, key, { tab: "approvals" });
      heights[`${label}_collapsed`] = await stableHeight(page);
      await expandPreview(page);
      heights[`${label}_expanded`] = await stableHeight(page);
    } finally { await context.close(); }
  }
  // ---- 4) axe-core: critical/serious/moderate = 0 on 7A surfaces ----
  const axeRuns = [];
  {
    const { context, page } = await pageFor("carol");
    try {
      await gotoTask(page, "richReview", { approval: true, tab: "approvals" });
      await expandPreview(page);
      const run = async (name) => { const res = await axeScan(page); const c = res.counts || {}; axeRuns.push({ name, critical: c.critical || 0, serious: c.serious || 0, moderate: c.moderate || 0, minor: c.minor || 0 }); };
      await run("richReview-unified-1440");
      await page.locator("#consoleDiffModeSplit").click(); await page.waitForTimeout(450);
      await run("richReview-split-1440");
      await page.locator("#consoleDiffModeUnified").click(); await page.waitForTimeout(350);
      await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await page.waitForTimeout(250);
      await page.locator("#consoleReviewCommentSelected").click(); await page.waitForTimeout(400);
      await run("richReview-comment-composer-1440");
      await page.locator("#consoleReviewCommentCancel").click().catch(() => {});
    } finally { await context.close(); }
  }
  {
    const { context, page } = await pageFor("carol");
    try {
      await gotoTask(page, "reviewEdge", { tab: "approvals" });
      await expandPreview(page);
      const res = await axeScan(page); const c = res.counts || {};
      axeRuns.push({ name: "reviewEdge-expanded-1440", critical: c.critical || 0, serious: c.serious || 0, moderate: c.moderate || 0, minor: c.minor || 0 });
    } finally { await context.close(); }
  }
  {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" });
    page.on("request", (r) => { if (!["GET", "HEAD", "OPTIONS"].includes(r.method())) requests.push({ method: r.method(), url: r.url() }); });
    try {
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.richReview.taskId, approval: state.tasks.richReview.executableApprovalId, lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page); await page.waitForTimeout(850);
      await expandPreview(page); await page.waitForTimeout(650);
      const res = await axeScan(page); const c = res.counts || {};
      axeRuns.push({ name: "richReview-mobile-390-dark-zh", critical: c.critical || 0, serious: c.serious || 0, moderate: c.moderate || 0, minor: c.minor || 0 });
    } finally { await context.close(); }
  }
  out.heights = heights;
  out.axe = axeRuns;
  out.requests = { nonGet: requests.length, sample: requests.slice(0, 5) };
  out.commentsMemory = {
    note: "Stage 7A comments/viewed are in-memory only; no localStorage/sessionStorage entries and no server writes.",
    storageLocalPrefixes: (out.richPreview?.storage?.local || []).map((k) => String(k).split(".").slice(0, 3).join(".")),
    storageDumpHasCommentText: /footer copy and keep scope|reviewed footer text|session only/.test(out.richPreview?.storage?.dump || ""),
    sessionKeys: out.richPreview?.storage?.session || [],
  };
  out.assertions = [];
  out.pass = true;
  const check = (name, ok, detail) => { out.assertions.push({ name, ok: Boolean(ok), detail }); if (!ok) out.pass = false; };
  if (!NO_ASSERT) {
    const t = baseline.targets;
    check("default Overview reviewA1 height unchanged vs 6C (937px)", heights.overview_a1 === t.defaultOverview.a1Px, `${heights.overview_a1} vs ${t.defaultOverview.a1Px}`);
    check("default Overview HOLDING height unchanged vs 6C (929px)", heights.overview_holding === t.defaultOverview.holdingPx, `${heights.overview_holding} vs ${t.defaultOverview.holdingPx}`);
    for (const [k, want] of [["overview_running", t.defaultOverview.runningPx], ["overview_done", t.defaultOverview.donePx], ["overview_queued", t.defaultOverview.queuedPx]]) check(`default Overview ${k} unchanged vs 6C (${want}px)`, heights[k] === want, `${heights[k]} vs ${want}`);
    check("default Approvals collapsed reviewA1: 6C baseline 1469px; final 1487px (+18px, 7B-UI honest choices hint wraps one extra line; queue hidden for 1 pending)", heights.approvals_collapsed_a1 === t.defaultApprovalsCollapsed.a1Px && heights.approvals_collapsed_a1_queue === false, `${heights.approvals_collapsed_a1} vs expected ${t.defaultApprovalsCollapsed.a1Px} (6C ${t.defaultApprovalsCollapsed.stage6CPx}; queue visible=${heights.approvals_collapsed_a1_queue})`);
    check("Approvals empty unchanged vs 6C (900px)", heights.approvals_empty === t.defaultApprovalsEmpty.a1Px, `${heights.approvals_empty} vs ${t.defaultApprovalsEmpty.a1Px}`);
    check("Approvals expanded reviewA1 measured (7A viewer; 6C baseline 2586px)", typeof heights.approvals_expanded_a1 === "number" && heights.approvals_expanded_a1 >= heights.approvals_collapsed_a1, `${heights.approvals_expanded_a1}px (6C ${t.approvalsExpanded.baseline6CPx}px)`);
    const rp = out.richPreview;
    check("rich preview collapsed by default with root rendered; 8 files / 9 hunks / 3 folds", rp.before.open === false && rp.expanded.files === 8 && rp.expanded.hunks === 9 && rp.expanded.folds === 3, JSON.stringify({ open: rp.before.open, files: rp.expanded.files, hunks: rp.expanded.hunks, folds: rp.expanded.folds }));
    check("rich summary matches fixture stats (8 files · +34 −16)", /8 files · \+34 −16/.test(rp.expanded.summary), rp.expanded.summary);
    check("Viewed progress + comment count update in memory (Viewed 3/8, 2 unresolved comments)", /Viewed 3\/8 files/.test(rp.withComments.viewedProgress) && /2 comments \(2 unresolved\)/.test(rp.withComments.commentCount), JSON.stringify({ v: rp.withComments.viewedProgress, c: rp.withComments.commentCount }));
    check("inline comment anchors path:Lx and path:Lx-Ly created", rp.withComments.comments.some((c) => /^web\/index\.html:L\d+$/.test(c.anchor || "")) && rp.withComments.comments.some((c) => /^web\/index\.html:L\d+-L\d+$/.test(c.anchor || "")), JSON.stringify(rp.withComments.comments.map((c) => c.anchor)));
    check("batch reflects unresolved-only (Send 2 notes; Unresolved comments: 2 · Resolved: 0) and honest note", /Send 2 notes/.test(rp.withComments.batch.send) && /Unresolved comments: 2/.test(rp.withComments.batch.summary) && /session|not persisted/i.test(rp.withComments.batch.honest + " " + rp.withComments.batch.preview), JSON.stringify(rp.withComments.batch));
    check("existing preview/review-note IDs preserved alongside rich diff", rp.withComments.legacyIds === true, JSON.stringify({ legacy: rp.withComments.legacyIds }));
    check("richFinal & reviewEdge previews render expanded with heights recorded", heights.richFinal_expanded > heights.richFinal_collapsed && heights.reviewEdge_expanded > heights.reviewEdge_collapsed, JSON.stringify({ richFinal: [heights.richFinal_collapsed, heights.richFinal_expanded], reviewEdge: [heights.reviewEdge_collapsed, heights.reviewEdge_expanded] }));
    check("axe-core critical/serious/moderate = 0 on 7A surfaces", axeRuns.every((r) => r.critical === 0 && r.serious === 0 && r.moderate === 0), JSON.stringify(axeRuns));
    check("zero page writes during 7A metrics (no non-GET requests)", requests.length === 0, JSON.stringify(requests.slice(0, 5)));
    check("comments/viewed stored in memory only (no comment text in localStorage; no sessionStorage; only ac.ui.v1.* prefs)", out.commentsMemory.storageDumpHasCommentText === false && out.commentsMemory.sessionKeys.length === 0 && out.commentsMemory.storageLocalPrefixes.every((p) => p === "ac.ui.v1"), JSON.stringify(out.commentsMemory));
  }
  out.generatedAtEnd = new Date().toISOString();
  fs.writeFileSync(path.join(EV, "metrics.json"), JSON.stringify(out, null, 2) + "\n");
  console.log("metrics.json written; pass=" + out.pass + "; assertions=" + out.assertions.filter((a) => a.ok).length + "/" + out.assertions.length);
  for (const a of out.assertions) console.log(`${a.ok ? "PASS" : "FAIL"} ${a.name} :: ${a.detail}`);
  if (!out.pass && !NO_ASSERT) process.exitCode = 3;
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}
