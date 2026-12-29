#!/usr/bin/env node
/*
 * Stage 18B — committed 5B (A3 structured annotations) full-browser Gate probe (task-221).
 *
 * Real Chrome + Stage 7 fixture (real coordinator + real web, trusted-header
 * actors, deterministic fixture state). This is explicitly a FIXTURE run,
 * NOT OIDC and NOT production: the fixture harness installs a fixed clock and
 * supplies X-Actor/X-Authenticated-* trusted headers. Real OIDC browser
 * evidence lives separately in evidence/ui/stage8r (Stage 8R FINAL) and
 * evidence/ui/stage8r/a1-correction (Stage 17A A1).
 *
 * Flow (fixture A, richReview: pending A1 CORRECTION, N=2):
 *   carol -> Review changes -> 2 line annotations (added/new-side + removed/old-side)
 *   + 1 resolved line comment + 1 file-level comment (both excluded)
 *   -> click "Approve correction" (CORRECT, partial 1/2)
 *   -> real coordinator persists annotations + previewDigest
 *   -> saved read-only annotations (actor/anchor/body) visible; submitted drafts cleared
 *   -> erin fresh context sees 2 saved / 0 session; axe; screenshots 1440 en light + 390 dark zh.
 * Fixture B (fresh state): failure path only — notification POST decision 500 is
 *   fulfilled by Playwright route (server-failure simulation only); draft kept,
 *   0 saved annotations, no decision recorded. Optional ?legacy=1 smoke.
 *
 * No app code changes. Writes only .artifacts/ui/stage18/** (+ temporary fixture
 * state cleaned by startFixture().stop()).
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import {
  REPO_ROOT, assert, axeScan, launchBrowser, openActorPage, sha256File,
  startFixture, urlFor, waitForConsole,
} from "./lib/harness.mjs";

const EV = process.env.STAGE18_EVIDENCE_DIR ? path.resolve(process.env.STAGE18_EVIDENCE_DIR) : path.join(REPO_ROOT, ".artifacts/ui/stage18");
const SHOTS = path.join(EV, "screens");
const API = path.join(EV, "api");
const LOGS = path.join(EV, "logs");
const sleep = (page, ms) => page.waitForTimeout(ms);

const checks = [];
const logLines = [];
const runtime = { startedAt: new Date().toISOString(), fixtureLayer: "Stage 7 fixture: real coordinator+web, trusted headers, fixed fixture clock; NOT OIDC", web: {} };
const evidence = { carol: {}, erin: {}, failure: {}, legacy: {} };
const screenshots = [];
const axeScans = {};

function log(line) { logLines.push(String(line)); }
function check(name, ok, detail = "") {
  checks.push({ name, ok: Boolean(ok), detail });
  log(`[${ok ? "PASS" : "FAIL"}] ${name}${detail === "" ? "" : " — " + String(detail).slice(0, 280)}`);
  return Boolean(ok);
}
function dataset(el) { return { ...el.dataset }; }
async function shot(page, name, { fullPage = false } = {}) {
  const file = path.join(SHOTS, name);
  await page.screenshot({ path: file, fullPage });
  const st = fs.statSync(file);
  const item = { name, bytes: st.size, sha256: sha256File(file) };
  return item;
}
async function apiGet(page, rel) {
  const r = await page.evaluate(async (u) => {
    const res = await fetch(u, { headers: { Accept: "application/json" }, credentials: "same-origin" });
    return { status: res.status, text: await res.text() };
  }, rel);
  return { ...r, json: (() => { try { return JSON.parse(r.text); } catch { return null; } })() };
}
function saveApi(name, value) { fs.writeFileSync(path.join(API, name), JSON.stringify(value, null, 2) + "\n"); }

async function openTask(browser, state, actor, key, { w = 1440, h = 900, lang = "en", theme = "light" } = {}) {
  const t = state.tasks[key];
  assert(t, `missing fixture task ${key}`);
  const { context, page, diag } = await openActorPage(browser, state, actor, {
    viewport: { width: w, height: h }, lang, theme,
  });
  const url = urlFor(state, { project: "P9", task: t.taskId, approval: t.approvalId, lang, theme });
  await page.goto(url, { waitUntil: "domcontentloaded" });
  await waitForConsole(page);
  await sleep(page, 1500);
  return { context, page, diag, task: t, url };
}

async function openReview(page) {
  const open = await page.evaluate(() => {
    const region = document.querySelector("#consoleReviewChanges");
    const diff = document.querySelector("#consoleReviewDiff");
    return Boolean(region && !region.hidden && region.getClientRects().length && diff && diff.getClientRects().length);
  });
  if (!open) {
    await page.locator("#consoleReviewChangesToggle").first().click();
    await page.waitForSelector("#consoleReviewDiff", { state: "visible", timeout: 12000 }).catch(() => {});
    await sleep(page, 700);
  }
  if (!(await page.locator('[data-review-file-index="0"] [data-diff-row]').count())) {
    await page.locator("#consoleReviewFileToggle-0").click().catch(() => {});
    await sleep(page, 600);
  }
  return page.locator("#consoleReviewDiff [data-diff-row]").count();
}

async function addLineComment(page, side, nth, text) {
  const base = side === "new"
    ? '[data-review-file-index="0"] [data-diff-row][data-change="true"][data-old-line=""][data-new-line]:not([data-new-line=""])'
    : '[data-review-file-index="0"] [data-diff-row][data-change="true"][data-new-line=""][data-old-line]:not([data-old-line=""])';
  const rows = page.locator(base);
  const n = await rows.count();
  assert(n > nth, `${side} changed rows missing (${n} <= ${nth})`);
  const row = rows.nth(nth);
  const before = await page.locator("[data-review-comment]").count();
  const anchor = await row.evaluate((el) => ({ old: el.dataset.oldLine, new: el.dataset.newLine, path: el.closest("[data-review-file-index]")?.getAttribute("data-path") || "" }));
  await row.locator('[data-review-action="diff-line-select"]').click();
  await sleep(page, 300);
  await page.locator("#consoleReviewCommentSelected").click();
  await sleep(page, 500);
  await page.locator("#consoleReviewCommentInput").waitFor({ state: "visible", timeout: 8000 });
  await page.locator("#consoleReviewCommentInput").fill(text);
  await sleep(page, 180);
  await page.locator("#consoleReviewCommentSave").click();
  await sleep(page, 650);
  const after = await page.locator("[data-review-comment]").count();
  return { anchor, before, after, saved: after > before };
}

async function addFileComment(page, text) {
  const before = await page.locator("[data-review-comment]").count();
  await page.locator("#consoleReviewFileTreeComment-0").click();
  await sleep(page, 500);
  await page.locator("#consoleReviewCommentInput").waitFor({ state: "visible", timeout: 8000 });
  await page.locator("#consoleReviewCommentInput").fill(text);
  await sleep(page, 180);
  await page.locator("#consoleReviewCommentSave").click();
  await sleep(page, 650);
  return { before, after: await page.locator("[data-review-comment]").count() };
}

async function resolveCommentByText(page, text) {
  const card = page.locator("[data-review-comment]").filter({ hasText: text }).first();
  await card.locator('[data-review-action="comment-resolve"]').click();
  await sleep(page, 500);
}

async function commentState(page) {
  return page.evaluate(() => {
    const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
    const cards = [...document.querySelectorAll("[data-review-comment]")].map((el) => ({
      text: txt(el), anchor: txt(el.querySelector("[data-review-comment-anchor]")),
      resolved: Boolean(el.querySelector('[data-review-action="comment-reopen"]')),
    }));
    const resolved = [...document.querySelectorAll("[data-review-comment-resolved]")].map((el) => txt(el));
    return { cards, unresolvedLineOrFile: cards.length, resolvedCount: resolved.length, resolvedText: resolved.map((x) => x.slice(0, 120)) };
  });
}

async function savedAnnotations(page) {
  return page.evaluate(() => {
    const txt = (s, el = document) => (el.querySelector(s)?.textContent || "").replace(/\s+/g, " ").trim();
    return [...document.querySelectorAll("[data-persisted-annotation]")].map((el) => ({
      ...el.dataset,
      context: el.closest("[data-persisted-annotations]")?.getAttribute("data-context") || "",
      actorText: txt("[data-persisted-annotation-actor]", el),
      anchorText: txt("[data-persisted-annotation-anchor]", el),
      bodyText: txt("[data-persisted-annotation-body]", el),
      sideText: txt("[data-persisted-annotation-side]", el),
      hunkText: txt("[data-persisted-annotation-hunk]", el),
      visible: Boolean(el.getClientRects().length),
    }));
  });
}

async function ensureSavedVisible(page) {
  await page.waitForSelector("[data-persisted-annotation]", { timeout: 15000 }).catch(() => {});
  if (!(await page.locator("[data-persisted-annotation]").count())) {
    // Decision history may be collapsed; open the first decision row.
    const summaries = page.locator("[data-decision-row] summary, [data-decision-row] details > summary");
    if (await summaries.count()) { await summaries.first().click().catch(() => {}); await sleep(page, 500); }
  }
  await sleep(page, 300);
}

async function runAxe(page, key) {
  const result = await axeScan(page);
  const critSer = (result.violations || []).filter((v) => v.impact === "critical" || v.impact === "serious");
  axeScans[key] = {
    violations: result.violations || [], incomplete: result.incomplete || [], passes: result.passes,
    criticalSeriousCount: critSer.length,
    criticalSeriousIds: critSer.map((v) => v.id),
  };
  return axeScans[key];
}

async function runSuccessFlow(browser, state, stateMeta) {
  runtime.web = stateMeta;
  const t = state.tasks.richReview;
  assert(t, "richReview fixture task missing");
  const approvalBefore = null; // fetched below
  let carol = null;
  try {
    carol = await openTask(browser, state, "carol", "richReview", { w: 1440, h: 900, lang: "en", theme: "light" });
    const page = carol.page;
    const beforeApi = await apiGet(page, `/api/v1/approvals/${t.approvalId}`);
    evidence.carol.approvalBefore = beforeApi.json;
    saveApi("approval-before-carol.json", beforeApi.json);
    check("fixture richReview: pending CORRECTION approval (N=2, carol can decide)",
      beforeApi.json?.kind === "CORRECTION" && beforeApi.json?.state === "PENDING" && beforeApi.json?.requiredApprovals === 2,
      { kind: beforeApi.json?.kind, state: beforeApi.json?.state, required: beforeApi.json?.requiredApprovals });
    check("fixture status is WAITING_DECISION (not real OIDC; Stage 7 fixture)",
      state.tasks.richReview.phase === "WAITING_DECISION" && state.tasks.richReview.approvalKind === "CORRECTION",
      { phase: state.tasks.richReview.phase, kind: state.tasks.richReview.approvalKind });

    const diffRows = await openReview(page);
    check("Review changes opens a real diff viewer with rows", diffRows > 0, { diffRows });

    const newText = "New-side note: keep the updated footer copy; verify the stage marker before release.";
    const oldText = "Old-side note: old footer copy removed; confirm the migration note references it.";
    const resolvedText = "Resolved note: footer meta line was checked and resolved (session-only; excluded).";
    const fileText = "File-level note: overall web/index.html footer change looks consistent (session-only; excluded).";
    const cNew = await addLineComment(page, "new", 0, newText);
    const cOld = await addLineComment(page, "old", 0, oldText);
    const cRes = await addLineComment(page, "new", 1, resolvedText);
    await resolveCommentByText(page, resolvedText);
    const cFile = await addFileComment(page, fileText);
    const before = await commentState(page);
    evidence.carol.commentAdds = { cNew, cOld, cRes, cFile, before };
    check("new-side line annotation added on an added row", cNew.saved && cNew.anchor.path === "web/index.html" && cNew.anchor.new !== "" && cNew.anchor.old === "", cNew);
    check("old-side line annotation added on a removed row", cOld.saved && cOld.anchor.path === "web/index.html" && cOld.anchor.old !== "" && cOld.anchor.new === "", cOld);
    check("resolved line comment exists (resolved, excluded from submission)", before.resolvedCount === 1, { resolvedCount: before.resolvedCount });
    check("file-level comment exists (excluded from submission)", before.cards.some((c) => /File-level note/.test(c.text)), before.cards.length);
    check("before decision: 0 saved annotations; session drafts only", (await savedAnnotations(page)).length === 0, (await savedAnnotations(page)).length);
    screenshots.push(await shot(page, "01-carol-drafts-before-decision-1440-en-light.png"));

    const postReqs = [];
    const reqPromise = page.waitForRequest((r) => r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname), { timeout: 20000 });
    const respPromise = page.waitForResponse((r) => r.request().method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname), { timeout: 20000 });
    page.on("request", (r) => { if (r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname)) postReqs.push(r); });
    await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-positive-choice="true"]').first().click();
    const req = await reqPromise;
    const resp = await respPromise;
    let posted = null;
    try { posted = req.postDataJSON(); } catch { posted = null; }
    const respText = await resp.text();
    let respJson = null; try { respJson = JSON.parse(respText); } catch { /* ignore */ }
    evidence.carol.post = { urlPath: new URL(req.url()).pathname, body: posted, status: resp.status(), response: respJson };
    saveApi("decision-post-body.json", posted || {});
    saveApi("decision-post-response.json", respJson || { raw: respText });
    check("POST decision succeeded (200/201) with real coordinator response", resp.status() === 200 || resp.status() === 201, { status: resp.status() });
    check("POST body choice is CORRECT (A1, not FINAL)", posted?.choice === "CORRECT", posted?.choice);
    const anns = Array.isArray(posted?.annotations) ? posted.annotations : [];
    const aNew = anns.find((a) => a.side === "new" && /New-side note/.test(a.body || ""));
    const aOld = anns.find((a) => a.side === "old" && /Old-side note/.test(a.body || ""));
    check("POST annotations[] = exactly 2 (new-side + old-side), excluded drafts absent",
      anns.length === 2 && Boolean(aNew) && Boolean(aOld) && !anns.some((a) => /Resolved note|File-level note/.test(a.body || "")),
      anns.map((a) => ({ side: a.side, line: a.line, endLine: a.endLine, hunk: a.hunk, body: String(a.body).slice(0, 30) })));
    check("annotations carry truthful old/new line anchors in web/index.html",
      aNew?.path === "web/index.html" && aNew?.line === 21 && aNew?.endLine === 21 && aOld?.path === "web/index.html" && aOld?.line === 21 && aOld?.endLine === 21,
      { newAnchor: aNew && { line: aNew.line, endLine: aNew.endLine, hunk: aNew.hunk }, oldAnchor: aOld && { line: aOld.line, endLine: aOld.endLine, hunk: aOld.hunk } });
    const previewDigest = beforeApi.json?.boundFacts?.preview?.previewDigest;
    check("POST annotations carry previewDigest matching boundFacts.preview.previewDigest (real digest)",
      Boolean(previewDigest) && anns.length === 2 && anns.every((a) => a.previewDigest === previewDigest),
      { previewDigest, posted: anns.map((a) => a.previewDigest) });
    check("POST annotations include truthful hunk headers (not fabricated)",
      Boolean(aNew?.hunk && /=?/.test(aNew.hunk) && /^@@ /.test(aNew.hunk)) && Boolean(aOld?.hunk && /^@@ /.test(aOld.hunk)),
      { newHunk: aNew?.hunk, oldHunk: aOld?.hunk });

    await ensureSavedVisible(page);
    let saved = await savedAnnotations(page);
    evidence.carol.saved = saved;
    check("saved annotations render after success: exactly 2 (decision history)",
      saved.filter((s) => s.context === "decision-history").length === 2 || saved.length === 2,
      saved.map((s) => ({ context: s.context, actor: s.actorText, path: s.path, side: s.side, line: s.line, body: String(s.bodyText).slice(0, 28), visible: s.visible })));
    const histSaved = saved.filter((s) => s.context !== "review-changes");
    check("saved display: actor carol@example.com on both; anchors new/old + bodies readable",
      histSaved.length === 2 && histSaved.every((s) => s.actorText === "carol@example.com" && s.path === "web/index.html" && String(s.line) === "21") &&
      histSaved.some((s) => s.side === "new" && /New-side note/.test(s.bodyText)) && histSaved.some((s) => s.side === "old" && /Old-side note/.test(s.bodyText)),
      histSaved.map((s) => ({ actor: s.actorText, side: s.side, line: s.line, path: s.path, body: String(s.bodyText).slice(0, 30) })));
    check("saved display includes previewDigest + hunk locator; anchored rows visible",
      histSaved.length === 2 && histSaved.every((s) => s.previewDigest === previewDigest && s.hunk && s.visible),
      histSaved.map((s) => ({ digest: s.previewDigest === previewDigest, hunk: s.hunk, visible: s.visible })));

    const afterState = await commentState(page);
    evidence.carol.commentStateAfter = afterState;
    check("submitted line drafts cleared from session after confirmed success",
      !afterState.cards.some((c) => /New-side note|Old-side note/.test(c.text)),
      afterState.cards.map((c) => c.text.slice(0, 60)));
    check("after success: resolved + file-level comments remain session-only (not saved as annotations)",
      (await page.locator("[data-persisted-annotation]").filter({ hasText: /Resolved note|File-level note/ }).count()) === 0,
      afterState.cards.length);

    const approvalAfter = await apiGet(page, `/api/v1/approvals/${t.approvalId}`);
    const taskAfter = await apiGet(page, `/api/v1/tasks/${t.taskId}`);
    evidence.carol.approvalAfter = approvalAfter.json;
    evidence.carol.taskAfter = taskAfter.json;
    saveApi("approval-after-carol.json", approvalAfter.json);
    saveApi("task-after-carol.json", taskAfter.json);
    const decs = approvalAfter.json?.decisions || [];
    const savedApiAnns = decs.flatMap((d) => (d.annotations || []).map((a) => ({ ...a, decisionActor: d.actor, choice: d.choice })));
    evidence.carol.apiAnnotations = savedApiAnns;
    check("API after partial CORRECT: approval PENDING (1/2), decision actor carol, 2 annotations persisted",
      approvalAfter.json?.state === "PENDING" && approvalAfter.json?.decisionCount === 1 && approvalAfter.json?.approvalsRemaining === 1 &&
      decs.some((d) => d.actor === "carol@example.com" && d.choice === "CORRECT" && (d.annotations || []).length === 2),
      { state: approvalAfter.json?.state, count: approvalAfter.json?.decisionCount, remaining: approvalAfter.json?.approvalsRemaining, decisions: decs.map((d) => ({ actor: d.actor, choice: d.choice, anns: (d.annotations || []).length })) });
    check("API annotations are 2 old/new lines in web/index.html with bodies + previewDigest",
      savedApiAnns.length === 2 && savedApiAnns.some((a) => a.side === "new" && a.line === 21 && a.previewDigest === previewDigest) && savedApiAnns.some((a) => a.side === "old" && a.line === 21 && a.previewDigest === previewDigest),
      savedApiAnns.map((a) => ({ side: a.side, line: a.line, path: a.path, digest: a.previewDigest === previewDigest, actor: a.actor, seq: a.seq })));
    check("API per-annotation actor/seq are present (Stage 18A contract) [recorded; may be absent before task-220 lands]",
      savedApiAnns.length === 2 && savedApiAnns.every((a) => a.actor === "carol@example.com" && Number(a.seq) >= 1),
      savedApiAnns.map((a) => ({ actor: a.actor, seq: a.seq })));

    // 1440 en light saved view: screenshot + axe.
    await page.locator("[data-persisted-annotation]").first().scrollIntoViewIfNeeded().catch(() => {});
    await sleep(page, 400);
    screenshots.push(await shot(page, "02-carol-saved-annotations-1440-en-light.png"));
    const axe1440 = await runAxe(page, "1440-en-light-saved-carol");
    check("axe 1440 en light saved-annotations view: 0 critical/serious", axe1440.criticalSeriousCount === 0, { criticalSerious: axe1440.criticalSeriousCount, ids: axe1440.criticalSeriousIds });
    evidence.carol.axe = { criticalSerious: axe1440.criticalSeriousCount, violations: axe1440.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodeCount })) };

    // Review changes persisted list (same page, already open).
    if (!(await page.evaluate(() => Boolean(document.querySelector("#consoleReviewDiff"))))) await openReview(page);
    const reviewSaved = (await savedAnnotations(page)).filter((s) => s.context === "review-changes");
    evidence.carol.reviewSaved = reviewSaved;
    check("Review changes also lists the 2 saved annotations (read-only)",
      (await page.locator("#consoleReviewPersistedAnnotations [data-persisted-annotation]").count()) === 2,
      await page.locator("#consoleReviewPersistedAnnotations [data-persisted-annotation]").count());

    await carol.context.close(); carol = null;
  } finally {
    if (carol) await carol.context.close().catch(() => {});
  }

  // erin fresh context: 390 dark zh (second approver; 2 saved / 0 session).
  let erin = null;
  try {
    erin = await openTask(browser, state, "erin", "richReview", { w: 390, h: 844, lang: "zh", theme: "dark" });
    await ensureSavedVisible(erin.page);
    const saved = await savedAnnotations(erin.page);
    const cstate = await commentState(erin.page);
    evidence.erin.saved = saved;
    evidence.erin.commentState = cstate;
    check("erin fresh context (390 dark zh) sees 2 saved annotations (carol actor/anchor/body)",
      saved.filter((s) => s.context !== "review-changes").length === 2 &&
      saved.every((s) => s.actorText === "carol@example.com" && s.path === "web/index.html" && String(s.line) === "21") &&
      saved.some((s) => s.side === "new" && /New-side note/.test(s.bodyText)) && saved.some((s) => s.side === "old" && /Old-side note/.test(s.bodyText)),
      saved.map((s) => ({ actor: s.actorText, side: s.side, line: s.line, body: String(s.bodyText).slice(0, 24), visible: s.visible })));
    check("erin fresh context has 0 session comments / 0 drafts (no carol session state)",
      cstate.cards.length === 0 && cstate.resolvedCount === 0, cstate);
    const erinApproval = await apiGet(erin.page, `/api/v1/approvals/${t.approvalId}`);
    evidence.erin.approval = erinApproval.json;
    saveApi("approval-erin-fresh.json", erinApproval.json);

    await erin.page.locator('[data-persisted-annotations][data-context="decision-history"] [data-persisted-annotation]').first().scrollIntoViewIfNeeded().catch(() => {});
    await sleep(pageSafe(erin), 500);
    screenshots.push(await shot(erin.page, "03-erin-saved-annotations-390-dark-zh.png"));
    const axe390 = await runAxe(erin.page, "390-dark-zh-saved-erin");
    check("axe 390 dark zh saved-annotations view: 0 critical/serious", axe390.criticalSeriousCount === 0, { criticalSerious: axe390.criticalSeriousCount, ids: axe390.criticalSeriousIds });
    evidence.erin.axe = { criticalSerious: axe390.criticalSeriousCount, violations: axe390.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodeCount })) };

    // Review changes persisted list for erin (needs opening Review changes on 390).
    const rows = await openReview(erin.page);
    await erin.page.waitForSelector("#consoleReviewPersistedAnnotations [data-persisted-annotation]", { timeout: 10000 }).catch(() => {});
    check("erin Review changes lists the 2 saved annotations (390 dark zh)",
      (await erin.page.locator("#consoleReviewPersistedAnnotations [data-persisted-annotation]").count()) === 2, { diffRows: rows });
    await erin.page.locator("#consoleReviewPersistedAnnotations [data-persisted-annotation]").first().scrollIntoViewIfNeeded().catch(() => {});
    await sleep(erin.page, 500);
    screenshots.push(await shot(erin.page, "04-erin-review-persisted-390-dark-zh.png"));
    const axe390Review = await runAxe(erin.page, "390-dark-zh-review-saved-erin");
    check("axe 390 dark zh Review changes saved-annotations view: 0 critical/serious", axe390Review.criticalSeriousCount === 0, { criticalSerious: axe390Review.criticalSeriousCount, ids: axe390Review.criticalSeriousIds });
    evidence.erin.axeReview = { criticalSerious: axe390Review.criticalSeriousCount, violations: axe390Review.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodeCount })) };
    evidence.erin.diag = { consoleErrors: erin.diag.consoleErrors, pageErrors: erin.diag.pageErrors, httpErrors: erin.diag.httpErrors, requestFailures: erin.diag.requestFailures };
    check("erin 390 context: no page errors (fixture trusted-header run)", (erin.diag.pageErrors || []).length === 0, erin.diag.pageErrors);
    await erin.context.close(); erin = null;
  } finally {
    if (erin) await erin.context.close().catch(() => {});
  }
}
function pageSafe(x) { return x.page; }

async function runFailureFlow(browser, state) {
  let carol = null;
  try {
    carol = await openTask(browser, state, "carol", "richReview", { w: 1440, h: 900, lang: "en", theme: "light" });
    const page = carol.page;
    await openReview(page);
    const draftText = "Failure-path note: this draft must stay session-only when the decision POST fails.";
    await addLineComment(page, "new", 0, draftText);
    const before = await commentState(page);
    await page.route("**/api/v1/approvals/*/decisions", async (route) => {
      if (route.request().method() !== "POST") return route.continue();
      await route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ code: "INTERNAL_ERROR", message: "simulated 500 (Stage 18B failure path only)" }) });
    });
    const reqPromise = page.waitForRequest((r) => r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname), { timeout: 20000 });
    const respPromise = page.waitForResponse((r) => r.request().method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname), { timeout: 20000 });
    await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-positive-choice="true"]').first().click();
    const req = await reqPromise;
    const resp = await respPromise;
    let body = null; try { body = req.postDataJSON(); } catch { /* ignore */ }
    let respText = await resp.text();
    await sleep(page, 1200);
    const after = await commentState(page);
    const afterSaved = await savedAnnotations(page);
    const alerts = await page.evaluate(() => [...document.querySelectorAll('[role="alert"], [data-code], .ac-field-error')].map((el) => (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim()).filter(Boolean).slice(0, 12));
    const bodyText = (await page.evaluate(() => (document.body?.innerText || "").replace(/\s+/g, " ").trim())).slice(0, 2500);
    const apiAfter = await apiGet(page, `/api/v1/approvals/${state.tasks.richReview.approvalId}`);
    evidence.failure = {
      routeSimulated: "Playwright page.route fulfilled decision POST with HTTP 500 only (server-failure simulation; no app code change)",
      postBody: body, status: resp.status(), responseText: respText.slice(0, 800),
      draftBefore: before, draftAfter: after, alerts: alerts.slice(0, 6), bodyTextHasError: /simulated 500|error|失败|retry|重试/i.test(bodyText),
      apiAfter: apiAfter.json ? { state: apiAfter.json.state, decisionCount: apiAfter.json.decisionCount, decisions: (apiAfter.json.decisions || []).length } : null,
    };
    saveApi("failure-decision-post-body.json", body || {});
    saveApi("failure-decision-response.json", { status: resp.status(), body: respText.slice(0, 1000) });
    saveApi("failure-approval-after.json", apiAfter.json);
    check("failure path: decision POST returned simulated 500", resp.status() === 500, resp.status());
    check("failure path: draft comment kept in session (no false clear/no optimistic save)",
      after.cards.some((c) => /Failure-path note/.test(c.text)) && afterSaved.length === 0,
      { drafts: after.cards.length, saved: afterSaved.length });
    check("failure path: error/retry feedback shown; no saved annotation; decision not recorded",
      (alerts.length > 0 || evidence.failure.bodyTextHasError) && afterSaved.length === 0 && apiAfter.json?.decisionCount === 0,
      { alerts: alerts.slice(0, 3), decisionCount: apiAfter.json?.decisionCount });
    await page.evaluate(() => window.scrollTo(0, 0)).catch(() => {});
    screenshots.push(await shot(page, "05-failure-draft-kept-0-saved-1440-en-light.png", { fullPage: true }));

    // Optional legacy smoke: unchanged legacy shell; no console persisted annotations.
    await page.goto(urlFor(state, { project: "P9", task: state.tasks.richReview.taskId, approval: state.tasks.richReview.approvalId, lang: "en", theme: "light", legacy: true }), { waitUntil: "domcontentloaded" });
    await sleep(page, 1100);
    const legacy = await page.evaluate(() => ({
      legacyShell: Boolean(document.querySelector("#legacyShell")),
      legacyVisible: Boolean(document.querySelector("#legacyShell")?.getClientRects?.().length),
      persisted: document.querySelectorAll("[data-persisted-annotation]").length,
      text: (document.body?.innerText || "").replace(/\s+/g, " ").slice(0, 200),
    }));
    evidence.legacy = legacy;
    check("optional ?legacy=1 smoke: legacy shell renders, no console saved-annotation nodes",
      legacy.legacyShell === true && legacy.persisted === 0, legacy);
    await carol.context.close(); carol = null;
  } finally {
    if (carol) await carol.context.close().catch(() => {});
  }
}

async function main() {
  fs.mkdirSync(SHOTS, { recursive: true });
  fs.mkdirSync(API, { recursive: true });
  fs.mkdirSync(LOGS, { recursive: true });
  const webDigest = await import("./lib/harness.mjs").then((m) => m.hashTree(path.join(REPO_ROOT, "clients/web")));
  runtime.web = { files: webDigest.files, bytes: webDigest.bytes, sha256: webDigest.sha256 };
  log(`Stage 18B probe: real Chrome + Stage 7 fixture (trusted headers, fixture clock) — NOT OIDC; web tree ${webDigest.sha256}`);
  const { browser, version } = await launchBrowser();
  runtime.browserVersion = version;
  log(`browser: ${version}`);

  let fixtureA = null;
  let fixtureB = null;
  try {
    fixtureA = await startFixture({ extraArgs: ["--stage7"] });
    runtime.fixtureA = { fixtureVersion: fixtureA.state.fixtureVersion, webUrl: fixtureA.state.webUrl, fixedNow: fixtureA.state.fixedNow, tasks: Object.keys(fixtureA.state.tasks).length };
    log(`fixture A ready: version=${fixtureA.state.fixtureVersion} webUrl=${fixtureA.state.webUrl} fixedNow=${fixtureA.state.fixedNow} tasks=${Object.keys(fixtureA.state.tasks).length}`);
    await runSuccessFlow(browser, fixtureA.state, runtime.web);
    await fixtureA.stop(); fixtureA = null;

    fixtureB = await startFixture({ extraArgs: ["--stage7"] });
    runtime.fixtureB = { fixtureVersion: fixtureB.state.fixtureVersion, webUrl: fixtureB.state.webUrl, fixedNow: fixtureB.state.fixedNow };
    log(`fixture B (fresh, failure path) ready: version=${fixtureB.state.fixtureVersion}`);
    await runFailureFlow(browser, fixtureB.state);
    await fixtureB.stop(); fixtureB = null;
  } finally {
    if (fixtureA) await fixtureA.stop().catch(() => {});
    if (fixtureB) await fixtureB.stop().catch(() => {});
    await browser.close().catch(() => {});
  }

  check("screenshots captured: 1440 en light + 390 dark zh saved views (+ before/failure)", screenshots.length >= 5 && screenshots.every((s) => s.bytes > 5000), screenshots.map((s) => [s.name, s.bytes]));
  runtime.finishedAt = new Date().toISOString();
  runtime.checks = checks;
  runtime.screenshots = screenshots;
  runtime.axe = axeScans;
  runtime.summary = { total: checks.length, passed: checks.filter((c) => c.ok).length, failed: checks.filter((c) => !c.ok).length };
  runtime.evidence = evidence;
  runtime.axe = axeScans;
  fs.writeFileSync(path.join(EV, "checks.json"), JSON.stringify(runtime, null, 2) + "\n");
  fs.writeFileSync(path.join(EV, "axe.json"), JSON.stringify(axeScans, null, 2) + "\n");
  fs.writeFileSync(path.join(EV, "logs/probe.log"), logLines.join("\n") + "\n");
  log(`summary: ${runtime.summary.passed}/${runtime.summary.total} passed`);
  const failed = checks.filter((c) => !c.ok);
  if (failed.length) { console.error("Stage 18B checks failed: " + failed.map((c) => c.name).join("; ")); process.exitCode = 1; }
}

main().catch((error) => {
  try {
    fs.mkdirSync(EV, { recursive: true });
    runtime.error = String(error?.stack || error);
    runtime.checks = checks;
    runtime.summary = { total: checks.length, passed: checks.filter((c) => c.ok).length, failed: checks.filter((c) => !c.ok).length };
    fs.writeFileSync(path.join(EV, "checks.json"), JSON.stringify(runtime, null, 2) + "\n");
    fs.writeFileSync(path.join(EV, "logs/probe.log"), logLines.join("\n") + "\n" + String(error?.stack || error) + "\n");
  } catch { /* best effort */ }
  console.error("Stage 18B probe error: " + (error?.message || error));
  process.exit(1);
});
