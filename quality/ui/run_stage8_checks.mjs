#!/usr/bin/env node
/*
 * Stage 8 checks for the approver default view.
 * Covers: baseline/static contract; default Approvals decision card (first-screen/story/tokens/
 * advisory/countdown/primaries/chrome); choices reachability & semantics (CORRECT/ACCEPT direct;
 * RETURN/REPLAN/REQUEST_REVISION/CANCEL confirm; 4/5-field bodies and 6-field line annotations; no replay/optimistic);
 * disclosures (Approval details / Technical details / Decisions history); Review changes
 * preserving all 7A capabilities; 7B-UI preservation; Overview hero; chrome/profile menu &
 * deep-link one-time notice; mobile 390/320/200% (no F7/side-by-side); layout+axe; 30-second
 * five-question artifact; write ledger/storage; RETURN behavior and fixture cleanup.
 *
 * Read-only except explicit decision POSTs on disposable --stage7 fixtures + menu prefs.
 * Usage: node quality/ui/run_stage8_checks.mjs [--out <path>] [--only S8-D01,...] [--no-axe] [--no-layout]
 */
import { deepStrictEqual } from "node:assert";
import fs from "node:fs";
import path from "node:path";
import { REPO_ROOT, UI_ARTIFACTS, assert, axeScan, hashTree, launchBrowser, openActorPage, relPath, startFixture, urlFor } from "./lib/harness.mjs";
import { verifyNodeReturn } from "./lib/stage8_return.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const EV = path.join(UI_ARTIFACTS, "stage8");
const CHECKS_PATH_DEFAULT = path.join(EV, "checks.json");
const argv = process.argv.slice(2);
function parseArgs(list) { const a = {}; for (let i = 0; i < list.length; i += 1) { const x = list[i]; if (x === "--out") { a.out = list[i + 1] || ""; i += 1; } else if (x.startsWith("--out=")) a.out = x.slice(6); else if (x === "--only") { a.only = list[i + 1] || ""; i += 1; } else if (x.startsWith("--only=")) a.only = x.slice(7); else if (x === "--allow-overwrite") a.allowOverwrite = true; else if (x === "--no-axe") a.noAxe = true; else if (x === "--no-layout") a.noLayout = true; } return a; }
const CLI = parseArgs(argv);
const CHECKS_PATH = CLI.out ? path.resolve(process.cwd(), CLI.out) : CHECKS_PATH_DEFAULT;
if (path.resolve(CHECKS_PATH) === path.resolve(CHECKS_PATH_DEFAULT) && fs.existsSync(CHECKS_PATH_DEFAULT) && !CLI.allowOverwrite) throw new Error(`refusing to overwrite Stage 8 checks ${relPath(CHECKS_PATH_DEFAULT)}; pass --out or --allow-overwrite`);
const ONLY = CLI.only ? new Set(CLI.only.split(",").map((s) => s.trim()).filter(Boolean)) : null;
const shouldRun = (id) => !ONLY || ONLY.has(id);
const baselinePath = path.join(REPO_ROOT, "quality/ui/test_baseline_stage8.json");
const tb = JSON.parse(fs.readFileSync(baselinePath, "utf8"));
const sleep = (page, ms) => page.waitForTimeout(ms);
const TOKENS = [["task-id", /\btask-\d+\b/g], ["rev", /\brev\s*\d+\b/gi], ["run-id", /\brun-\d+\b/g], ["epoch", /\bepoch\s*\d+\b/gi], ["node-id", /\bnode\s*N\d+\b/gi], ["approval-id", /\bapproval-\d+\b/g], ["sha256", /\bsha256:[0-9a-f]{6,}/gi], ["raw PENDING", /\braw\s+PENDING\b/g], ["PENDING", /\bPENDING\b/g], ["truncated", /\btruncated\b/gi], ["schema", /\bschema\b/gi], ["executable", /\bexecutable\b/gi], ["boundDigest", /\bboundDigest\b|bound digest/gi], ["previewDigest", /\bpreviewDigest\b|preview digest/gi], ["baselineDigest", /\bbaselineDigest\b|baseline digest/gi], ["workspaceRev", /\bworkspaceRev\b/gi], ["A4", /A4\s+revalidat/gi], ["SOP action", /\bstop-new-writes\b/gi], ["API enum", /\b(?:CORRECT|ACCEPT|RETURN|REPLAN|REQUEST_REVISION|CANCEL)\b/g], ["Approval KIND", /Approval\s+(?:CORRECTION|FINAL)\b/g], ["SOP projection", /SOP projection/gi]];
const ADVISORY = /\badvisory\b/gi;
const COUNTDOWNS = [/\b\d+\s*s\s+remaining\b/g, /\bExpires?\s+in\s+[^.;\n]{1,24}/g, /\b(?:expires?\s+)?in\s+\d+\s*m(?:\s+\d+\s*s)?/gi, /约\s*\d+\s*(?:分钟|小时|秒)后?过期/g];
const checks = []; const artifacts = {}; const ledger = { nonGet: [], storage: [], allNonGet: [] };
let fixture; let state; let browser;
function check(id, name, priority, fn) { if (!shouldRun(id)) return Promise.resolve(); return (async () => { const t0 = Date.now(); ledger.nonGet.length = 0; ledger.storage.length = 0; try { const r = await fn(); const writes = ledger.nonGet.slice(); ledger.allNonGet.push(...writes); checks.push({ id, name, priority, status: "passed", durationMs: Date.now() - t0, artifacts: r ?? null, writes }); console.log(`  [PASS] ${name}${r ? " :: " + JSON.stringify(r).slice(0, 150) : ""}`); return r; } catch (e) { const writes = ledger.nonGet.slice(); ledger.allNonGet.push(...writes); checks.push({ id, name, priority, status: "failed", durationMs: Date.now() - t0, error: String(e?.message || e), writes }); console.error(`  [FAIL] ${name}\n        ${String(e?.message || e).slice(0, 750)}`); return null; } })(); }
async function withPage(actor, opts, fn, { track = true } = {}) {
  const { context, page, diag } = await openActorPage(browser, state, actor, opts);
  if (track) page.on("request", (r) => { if (!["GET", "HEAD", "OPTIONS"].includes(r.method())) ledger.nonGet.push({ method: r.method(), path: new URL(r.url()).pathname, actor, stage8: true }); });
  try { return await fn(page, diag); } finally { await context.close().catch(() => {}); }
}
async function api(actor, pathname, { method = "GET", body } = {}) {
  const actorEntry = state.actors[actor]; const headers = { Accept: "application/json", ...(actorEntry ? actorEntry.headers : {}) };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const r = await fetch(`${state.coordinatorUrl}${pathname}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  let parsed = null; try { parsed = await r.json(); } catch { parsed = null; }
  return { status: r.status, body: parsed };
}
async function gotoApproval(page, key, opts = {}) { const t = state.tasks[key]; await page.goto(urlFor(state, { project: "P9", task: t.taskId, approval: t.approvalId, lang: opts.lang || "en", theme: opts.theme || "light" }), { waitUntil: "domcontentloaded" }); await waitWorkbenchReady(page); await openWorkbenchTab(page, "approvals"); await sleep(page, 900); }
async function gotoOverview(page, key, opts = {}) { const t = state.tasks[key]; await page.goto(urlFor(state, { project: "P9", task: t.taskId, lang: opts.lang || "en", theme: opts.theme || "light" }), { waitUntil: "domcontentloaded" }); await waitWorkbenchReady(page); await sleep(page, 900); }
async function clickMatching(page, selectors, textRe, { timeout = 6000 } = {}) {
  for (const sel of selectors) { const l = page.locator(sel).first(); if (await l.count() && await l.isVisible().catch(() => false)) { await l.click({ timeout }).catch(() => {}); await sleep(page, 650); return true; } }
  if (textRe) { const l = page.locator("button, a, summary, [role='button']").filter({ hasText: textRe }).first(); if (await l.count() && await l.isVisible().catch(() => false)) { await l.click({ timeout }).catch(() => {}); await sleep(page, 650); return true; } }
  return false;
}
async function ensureMenuOpen(page) {
  if (await page.locator("#consoleProfileMenuPanel").isVisible().catch(() => false)) return;
  await clickMatching(page, ["#consoleProfileMenuButton"], null);
  await page.waitForFunction(() => { const m = document.querySelector("#consoleProfileMenuPanel"); return Boolean(m && m.getClientRects().length > 0); }, null, { timeout: 6000 }).catch(() => {});
  await sleep(page, 350);
}
async function openReviewChanges(page) {
  const state0 = await page.evaluate(() => { const s = document.querySelector("#consoleReviewChanges"); const t = document.querySelector("#consoleReviewChangesToggle"); return { sect: Boolean(s && !s.hidden && s.getClientRects().length > 0), exp: t?.getAttribute("aria-expanded") || "" }; });
  if (!state0.sect) { await clickMatching(page, ["#consoleReviewChangesToggle", "[data-action='review-changes']"], /Review changes|查看变更|审查变更/i); await page.waitForFunction(() => { const s = document.querySelector("#consoleReviewChanges"); return Boolean(s && !s.hidden && s.getClientRects().length > 0); }, null, { timeout: 8000 }).catch(() => {}); await sleep(page, 500); }
  const diffOpen = () => page.evaluate(() => Boolean(document.querySelector("#consoleReviewDiff") && document.querySelector("#consoleReviewDiff").getClientRects().length > 0));
  if (!(await diffOpen())) {
    const sum = page.locator("#consoleApprovalPreviewSummary").first();
    if (await sum.count() && await sum.isVisible().catch(() => false)) { await sum.click(); await sleep(page, 850); }
  }
  await sleep(page, 400);
  return diffOpen();
}
async function openDetails(page, sel) {
  const open = await page.evaluate((s) => Boolean(document.querySelector(s)?.open), sel);
  if (open) return true;
  const sum = page.locator(`${sel} > summary`).first();
  if (await sum.count()) { await sum.click(); await sleep(page, 650); } else { await clickMatching(page, [sel], null); }
  return page.evaluate((s) => Boolean(document.querySelector(s)?.open), sel);
}
async function openOtherChoices(page) { return openDetails(page, "#consoleApprovalOtherChoices"); }
async function readState(page) {
  return page.evaluate(({ TOK, ADV }) => {
    const q = (s) => document.querySelector(s); const qa = (s) => [...document.querySelectorAll(s)]; const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
    const vis = (e) => Boolean(e && e.getClientRects && e.getClientRects().length > 0 && !e.hidden);
    const text = (document.body.innerText || "").replace(/\u00a0/g, " ");
    const panel = [...document.querySelectorAll("#consoleTabPanel-approvals, #consoleTabPanel-overview, [role='tabpanel']")].find(vis);
    const panelText = t(panel);
    // Task title is creator-authored content (e.g. fixture title "... (run-01)"); exclude it from the internal-token scan.
    const titleText = t(q("#consoleWorkspaceTitle"));
    const scanText = titleText ? text.split(titleText).join(" ") : text;
    const tokens = {}; for (const [name, src] of TOK) { const m = scanText.match(new RegExp(src, "g")) || []; if (m.length) tokens[name] = m.length; }
    const advisory = (text.match(new RegExp(ADV, "g")) || []);
    const cdAll = [...text.matchAll(/\bExpires?\s+in\s+~?\d+\s*(?:min|m|h|小时|分钟)[^.;\n]{0,8}|\b\d+\s*s\s+remaining\b|约\s*~?\d+\s*(?:分钟|小时)[^。；\n]{0,6}/gi)].map((m) => m[0].replace(/\s+/g, " ").trim());
    const primaries = qa("button.primary, .ac-btn-primary, [data-primary='true']").filter(vis).map((b) => ({ id: b.id || "", text: t(b).slice(0, 50), inPanel: Boolean(b.closest("#consoleTabPanel-approvals, #consoleTabPanel-overview")), top: Math.round(b.getBoundingClientRect().top), inViewport: b.getBoundingClientRect().top >= 0 && b.getBoundingClientRect().bottom <= window.innerHeight + 2 }));
    const choices = qa("#consoleApprovalChoices [data-wb-action='decide'], #consoleApprovalOtherChoices [data-wb-action='decide'], #consoleApprovalChoices button[data-choice], #consoleApprovalOtherChoices button[data-choice]").filter(vis).map((b) => ({ choice: b.getAttribute("data-choice"), text: t(b).slice(0, 44), top: Math.round(b.getBoundingClientRect().top), primary: /primary/.test(String(b.className || "")), inOther: Boolean(b.closest("#consoleApprovalOtherChoices")), inViewport: b.getBoundingClientRect().top >= 0 && b.getBoundingClientRect().bottom <= window.innerHeight + 2 }));
    const choiceAll = qa("#consoleApprovalChoices [data-choice], #consoleApprovalOtherChoices [data-choice]").map((b) => ({ choice: b.getAttribute("data-choice"), text: t(b).slice(0, 44), visible: vis(b), inOther: Boolean(b.closest("#consoleApprovalOtherChoices")) }));
    const other = q("#consoleApprovalOtherChoices") ? { exists: true, open: Boolean(q("#consoleApprovalOtherChoices").open), summary: t(q("#consoleApprovalOtherChoices > summary")), visible: vis(q("#consoleApprovalOtherChoices")) } : { exists: false };
    const fs = (() => { const d = q("#consoleApprovalDetailTitle"); const r = (e) => e ? Math.round(e.getBoundingClientRect().top) : null; const change = q("#consoleApprovalChangeSummary"); const primary = primaries.find((p) => p.inPanel) || null; return { title: t(d), titleTop: r(d), statusText: t(q("#consoleApprovalStatus")), statusTop: r(q("#consoleApprovalStatus")), changeSummary: t(change), changeSummaryTop: r(change), who: t(q("#consoleApprovalWho")), quorum: t(q("#consoleApprovalQuorum")), countdown: t(q("#consoleApprovalCountdown")), countdownTop: r(q("#consoleApprovalCountdown")), advisory: t(q("#consoleApprovalAdvisory")), primaryText: primary?.text || "", primaryTop: primary?.top ?? null, primaryInViewport: primary?.inViewport ?? null, choicesTop: choices.length ? Math.min(...choices.map((c) => c.top)) : null, choicesInViewport: choices.some((c) => c.inViewport), consequence: t(q("#consoleApprovalConsequence")), consequenceKind: q("#consoleApprovalConsequence")?.getAttribute("data-consequence") || "", consequenceTop: r(q("#consoleApprovalConsequence")), consequenceVisible: vis(q("#consoleApprovalConsequence")), workspaceTitle: t(q("#consoleWorkspaceTitle")), rawTitleAttr: q("#consoleWorkspaceTitle")?.getAttribute("data-raw-title") || "" }; })();
    const chrome = {
      projectInputVisible: vis(q("#consoleProject")), projectInputValue: q("#consoleProject")?.value || null,
      legacyVisible: qa("a, button, [role='menuitem']").filter(vis).filter((e) => /Legacy cards|Legacy console|旧版控制台|旧版入口/i.test(e.innerText || "")).length,
      advancedVisible: qa("a, button, [role='menuitem']").filter(vis).filter((e) => /Advanced\s*\/\s*Developer|^Advanced$|^Developer$/i.test(t(e))).length,
      needsOccurrences: (text.match(/Needs you|待你处理|需要你/g) || []).length,
      needsCountEl: q("#consoleNeedsCount") ? { exists: true, text: t(q("#consoleNeedsCount")), visible: vis(q("#consoleNeedsCount")) } : { exists: false },
      deepLinkNoticeVisible: vis(q("#consoleDeepLinkNotice")), deepLinkNoticeText: t(q("#consoleDeepLinkNotice")).slice(0, 140),
      legacyNoteVisible: vis(q("#consoleWorkspaceNote")),
      profileButton: q("#consoleProfileMenuButton") ? { exists: true, visible: vis(q("#consoleProfileMenuButton")), text: t(q("#consoleProfileMenuButton")).slice(0, 40) } : { exists: false },
      newTask: q("#consoleNewTask") ? { visible: vis(q("#consoleNewTask")), text: t(q("#consoleNewTask")).slice(0, 30), primary: /primary/.test(String(q("#consoleNewTask").className || "")) } : { exists: false },
    };
    const queue = q("#consoleReviewQueue") ? { visible: vis(q("#consoleReviewQueue")), summary: t(q("#consoleReviewQueueSummary")), next: q("#consoleNextPendingApproval") ? { visible: vis(q("#consoleNextPendingApproval")), nextId: q("#consoleNextPendingApproval").getAttribute("data-next-approval-id") } : null } : null;
    const disclosures = qa("summary").filter(vis).map((s) => ({ text: t(s), id: s.parentElement?.id || "" }));
    const detailsState = Object.fromEntries(["consoleApprovalDetails", "consoleApprovalTechnicalDetails", "consoleApprovalDecisionsDetails", "consoleReviewNoteDetails", "consoleReviewChanges", "consoleApprovalOtherChoices"].map((id) => { const e = q(`#${id}`); return [id, e ? { exists: true, open: Boolean(e.open), visible: vis(e) } : { exists: false }]; }));
    return {
      url: location.pathname + location.search, docHeight: document.documentElement.scrollHeight, scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth, overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, titleText,
      rootHeight: Math.round(document.querySelector("#consoleRoot")?.getBoundingClientRect().height || document.documentElement.scrollHeight),
      text: text.slice(0, 2500), panelText: panelText.slice(0, 1800), tokens, tokenCount: Object.values(tokens).reduce((a, b) => a + b, 0), advisory: { count: advisory.length, samples: [...new Set(advisory.map((a) => a.toLowerCase()))] }, countdownSamples: cdAll,
      primaries, choices, choiceAll, other, firstScreen: fs, chrome, queue, disclosures, detailsState,
      toolbarVisible: vis(q("#consoleReviewDiffToolbar")), diffOpen: Boolean(q("#consoleReviewDiff") && vis(q("#consoleReviewDiff"))), previewOpen: Boolean(q("#consoleApprovalPreviewDetails")?.open),
      approvalId: q("#consoleApprovalDetail")?.getAttribute("data-approval-id") || q("#consoleApprovalDetail")?.getAttribute("data-approval-id") || null,
      dialogVisible: qa("[role='dialog'], [role='alertdialog']").filter(vis).length,
      blockedVisible: vis(q("#consoleApprovalBlockedReason")) || vis(q("#consoleApprovalChoicesEmpty")),
    };
  }, { TOK: TOKENS.map(([n, r]) => [n, r.source]), ADV: ADVISORY.source });
}
async function readHistory(page) { return page.evaluate(() => { const q = (s) => document.querySelector(s); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); return [...document.querySelectorAll("[data-decision-row]")].map((r) => { const c = r.querySelector("[data-decision-reason]"); const d = r.querySelector("details[data-decision-reason-details]"); const vis = Boolean(r.getClientRects().length); return { visible: vis, hasReason: r.getAttribute("data-has-reason"), text: t(r).slice(0, 200), reasonLen: c?.getAttribute("data-reason-length") || null, isLong: c?.getAttribute("data-decision-reason-long") || null, label: t(r.querySelector("[data-decision-reason-label]")), reasonText: (r.querySelector("[data-decision-reason-text]")?.textContent || ""), details: Boolean(d), detailsOpen: d ? d.open : null, summary: t(d?.querySelector("summary")), reasonNodes: r.querySelectorAll("[data-decision-reason]").length }; }); }); }
async function readConfirm(page) { return page.evaluate(() => { const q = (s) => document.querySelector(s); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); const r = q("#consoleConfirmReason"); const s = q("#consoleConfirmSubmit"); const c = q("#consoleConfirmReasonCount"); const e = q("#consoleConfirmError"); const d = q("#consoleConfirmDialog"); return { visible: Boolean(d && d.getClientRects().length > 0), kind: s?.getAttribute("data-confirm-kind") || "", choice: s?.getAttribute("data-choice") || "", text: t(d).slice(0, 600), reasonValue: r ? r.value : null, reasonMax: r?.getAttribute("maxlength") || "", counter: t(c), counterOver: c?.getAttribute("data-over") || null, errVisible: Boolean(e && e.getClientRects().length > 0), errCode: e?.getAttribute("data-code") || "", errText: t(e), submitDisabled: Boolean(s?.disabled), focus: document.activeElement?.id || "", fields: [...document.querySelectorAll("#consoleConfirmDialog input, #consoleConfirmDialog textarea, #consoleConfirmDialog select")].map((x) => x.id), consequences: [...document.querySelectorAll("#consoleConfirmConsequences [data-confirm-consequence]")].map((x) => t(x)) }; }); }
async function readReview(page) {
  return page.evaluate(() => { const q = (s) => document.querySelector(s); const qa = (s) => [...document.querySelectorAll(s)]; const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); const vis = (e) => Boolean(e && e.getClientRects && e.getClientRects().length > 0 && !e.hidden); const root = q("#consoleReviewDiff"); return { diffOpen: Boolean(root && vis(root)), mode: root?.getAttribute("data-diff-mode") || null, wrap: root?.getAttribute("data-diff-wrap") || null, ws: root?.getAttribute("data-diff-whitespace") || null, narrow: root?.getAttribute("data-narrow-forced") || null, summary: t(q("#consoleReviewDiffSummary")), viewed: t(q("#consoleReviewViewedProgress")), viewedData: { v: q("#consoleReviewViewedProgress")?.getAttribute("data-viewed"), t: q("#consoleReviewViewedProgress")?.getAttribute("data-total") }, commentCount: t(q("#consoleReviewCommentCount")), files: qa("[data-preview-file]").map((f) => ({ path: f.getAttribute("data-path"), status: f.getAttribute("data-status"), collapsed: f.getAttribute("data-collapsed"), binary: f.getAttribute("data-binary"), protected: f.getAttribute("data-protected"), outsideAllow: f.getAttribute("data-outside-allow"), truncated: f.getAttribute("data-truncated") })), fileRows: qa("[data-review-file-row]").map((r) => ({ path: r.getAttribute("data-path"), viewed: r.getAttribute("data-viewed") })), hunks: qa("[data-diff-hunk]").length, rows: qa("[data-diff-row]").length, folds: qa("[data-diff-fold]").length, noNewline: qa("[data-diff-no-newline]").length, rawDiffs: qa("[data-wb-diff-text]").length, malformedNotice: t(q(".ac-diff-malformed")), malformedFallback: qa("pre[data-diff-malformed-fallback]").length, comments: qa("[data-review-comment]").map((c) => ({ id: c.getAttribute("data-comment-id"), anchor: c.getAttribute("data-anchor"), kind: c.getAttribute("data-kind"), resolved: c.getAttribute("data-resolved"), text: t(c.querySelector("[data-review-comment-text]") || c).slice(0, 120) })), resolved: qa("[data-review-comment-resolved]").length, position: t(q("#consoleDiffChangePosition")), toolbar: { wrap: q("#consoleDiffWrapToggle") ? { p: q("#consoleDiffWrapToggle").getAttribute("aria-pressed"), vis: vis(q("#consoleDiffWrapToggle")) } : null, ws: q("#consoleDiffWhitespaceToggle") ? { p: q("#consoleDiffWhitespaceToggle").getAttribute("aria-pressed"), vis: vis(q("#consoleDiffWhitespaceToggle")) } : null, split: q("#consoleDiffModeSplit") ? { p: q("#consoleDiffModeSplit").getAttribute("aria-pressed"), dis: Boolean(q("#consoleDiffModeSplit").disabled), vis: vis(q("#consoleDiffModeSplit")), aria: q("#consoleDiffModeSplit").getAttribute("aria-disabled") } : null, unified: q("#consoleDiffModeUnified") ? { p: q("#consoleDiffModeUnified").getAttribute("aria-pressed"), vis: vis(q("#consoleDiffModeUnified")) } : null, prev: q("#consoleDiffPrevChange") ? { vis: vis(q("#consoleDiffPrevChange")) } : null, next: q("#consoleDiffNextChange") ? { vis: vis(q("#consoleDiffNextChange")) } : null, f7Hint: t(q("#consoleDiffF7Hint")), f7HintVis: vis(q("#consoleDiffF7Hint")), narrowHintVis: vis(q("#consoleDiffNarrowHint")) }, batch: q("#consoleReviewBatch") ? { open: q("#consoleReviewBatch").getAttribute("data-open"), u: q("#consoleReviewBatch").getAttribute("data-unresolved"), r: q("#consoleReviewBatch").getAttribute("data-resolved"), summary: t(q("#consoleReviewBatchSummary")), send: t(q("#consoleReviewBatchSend")), sendDisabled: Boolean(q("#consoleReviewBatchSend")?.disabled), preview: t(q("#consoleReviewBatchPreview")), useSteerDisabled: Boolean(q("#consoleReviewBatchUseSteer")?.disabled), honest: t(q("#consoleReviewBatchHonest")), note: t(q("#consoleReviewBatchNote")) } : null, note: { open: Boolean(q("#consoleReviewNoteDetails")?.open), input: q("#consoleReviewNoteInput")?.value || null, reviews: qa("#consoleReviewNoteFiles [data-review-file]").length }, selectionBar: vis(q("#consoleReviewSelectionBar")), composer: Boolean(q("#consoleReviewCommentComposer")), sheet: q("#consoleReviewCommentSheetDialog") ? { visible: vis(q("#consoleReviewCommentSheetDialog")), input: Boolean(q("#consoleReviewCommentSheetInput")), counter: t(q("#consoleReviewCommentSheetCounter")) } : null, sheetDialog: Boolean(q("#consoleReviewCommentSheetDialog")), sheetInput: Boolean(q("#consoleReviewCommentSheetInput")) }; });
}
async function addLineComment(page, text, nth = 0) { await page.locator('[data-review-action="diff-row-comment"]').nth(nth).click(); await sleep(page, 420); await page.locator("#consoleReviewCommentInput").fill(text); await sleep(page, 220); await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 500); }
async function addNote(page, text, refPath = "web/index.html") { await openDetails(page, "#consoleReviewNoteDetails"); await page.locator("#consoleReviewNoteInput").fill(text); let ref = null; if (refPath && await page.locator(`#consoleReviewNoteFiles button[data-review-file][data-path="${refPath}"]`).count()) ref = page.locator(`#consoleReviewNoteFiles button[data-review-file][data-path="${refPath}"]`).first(); else if (await page.locator("#consoleReviewNoteFiles button[data-review-file]").count()) ref = page.locator("#consoleReviewNoteFiles button[data-review-file]").first(); if (ref) { await ref.click(); await sleep(page, 250); } await sleep(page, 250); }
async function batchPreview(page) { await openDetails(page, "#consoleReviewNoteDetails"); if (await page.locator("#consoleReviewBatchSend").count() && (await page.locator("#consoleReviewBatch").getAttribute("data-open")) !== "true") { await page.locator("#consoleReviewBatchSend").click(); await sleep(page, 450); } return page.evaluate(() => (document.querySelector("#consoleReviewBatchPreview")?.innerText || "").trim()); }
const norm = (s) => String(s || "").replace(/\r\n?/g, "\n").replace(/[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g, "").trim();
async function waitDecisionPost(page) { return page.waitForResponse((r) => { try { return new URL(r.url()).pathname.endsWith("/decisions") && r.request().method() === "POST"; } catch { return false; } }, { timeout: 20000 }); }

// D02/R02: file comments contribute to the reason only. A line comment
// additionally binds a structured annotation to the approval's exact preview.
async function fileCommentBatch(page, comment, note) {
  await page.locator('[data-review-action="diff-file-comment"][data-path="web/index.html"]').click();
  await page.locator("#consoleReviewCommentInput").fill(comment);
  await page.locator("#consoleReviewCommentSave").click();
  await addNote(page, note);
  const batch = await batchPreview(page);
  assert(batch.includes(note) && batch.includes(comment) && batch.includes("References:\n- web/index.html"), "missing note, file comment or reference in batch");
  return batch;
}
async function decisionApproval(key) {
  const { status, body } = await api("carol", `/v1/approvals/${state.tasks[key].approvalId}`);
  assert(status === 200 && body?.approvalId === state.tasks[key].approvalId, `${key} approval read failed: ${status}`);
  return body;
}
function assertLineCorrection(body, approval, batch, comment, line) {
  const preview = approval.boundFacts.preview;
  const path = "web/index.html";
  const hunk = preview.files.find((file) => file.path === path).diff.split("\n")[0];
  assert(batch.includes(comment) && batch.includes("References:\n- web/index.html"), "missing line comment or reference in batch");
  assert(/^sha256:[0-9a-f]{64}$/.test(preview.previewDigest), "missing approval preview digest");
  deepStrictEqual(body, {
    choice: "CORRECT", expectedTaskRev: approval.taskRev, expectedApprovalRev: approval.approvalRev,
    boundDigest: approval.boundDigest, reason: norm(batch),
    annotations: [{ path, side: "new", line, endLine: line, hunk, body: comment, previewDigest: preview.previewDigest }],
  });
}

async function main() {
  const { sha256: digest, files, bytes } = hashTree(path.join(REPO_ROOT, "clients/web"));
  const web = { digest, files, bytes };
  fixture = await startFixture({ extraArgs: ["--stage7"] });
  state = fixture.state;
  try {
    browser = (await launchBrowser()).browser;
    // ---------------- S8-F01 fixture/baseline/static contract ----------------
    await check("S8-F01", "Fixture/baseline/static contract: 241 tasks; pinned baseline digest and manifest; Stage 8 module/routes/tests present; pinned 8A IDs exist on default Approvals; legacy/old IDs preserved; 0 writes", "P0", async () => {
      assert(Object.keys(state.tasks).length === 241, `tasks ${Object.keys(state.tasks).length}`);
      const before = Object.entries(tb.baselineArtifacts.before);
      const prior = Object.values(tb.priorEvidence).flatMap((files) => Object.values(files));
      assert(prior.length === 39 && before.length === 14, `incomplete Stage 8 manifest: ${prior.length} prior, ${before.length} before`);
      for (const info of [...prior, ...before.map(([, info]) => info), ...["baseline.json", "baseline.md", "reviewer-report.md"].map((name) => tb.baselineArtifacts[name])]) {
        assert(/^[0-9a-f]{64}$/.test(info?.sha256), "missing or invalid baseline digest");
      }
      assert(tb.baselineWeb.digest === "f726361f1a503f8b6af58dd2e190a4f56fcff975dd22f3cfbeb5f645afc05260", "baseline before-tree digest");
      assert(fs.existsSync(path.join(REPO_ROOT, "clients/web/console/core/defaultview.js")), "defaultview.js missing");
      assert(fs.existsSync(path.join(REPO_ROOT, "clients/web/tests/stage8_behavior.mjs")), "stage8_behavior.mjs missing");
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        const ids = await page.evaluate(() => ["consoleApprovalDetail", "consoleApprovalDetailTitle", "consoleApprovalStatus", "consoleApprovalCountdown", "consoleApprovalChangeSummary", "consoleApprovalWho", "consoleApprovalQuorum", "consoleApprovalAdvisory", "consoleApprovalChoices", "consoleApprovalOtherChoices", "consoleReviewChangesToggle", "consoleReviewNoteDetails", "consoleApprovalDetails", "consoleApprovalDecisionsDetails", "consoleApprovalTechnicalDetails", "consoleProfileMenuButton", "consoleNeedsCount"].map((id) => ({ id, exists: Boolean(document.getElementById(id)) })));
        const missing = ids.filter((x) => !x.exists);
        assert(missing.length === 0, `pinned 8A IDs missing: ${JSON.stringify(missing)}`);
        const compat = await page.evaluate(() => ["consoleApprovalPreview", "consoleReviewNote", "consoleReviewNoteDetails", "consoleConfirmDialog", "consoleApprovalPreflight", "consoleTechnicalJson", "consoleApprovalList"].filter((id) => Boolean(document.getElementById(id))));
        assert(compat.includes("consoleApprovalPreview") && (compat.includes("consoleReviewNoteDetails") || compat.includes("consoleReviewNote")), `compat IDs missing (found ${JSON.stringify(compat)})`);
        assert(ledger.nonGet.length === 0, `F01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { tasks: 241, beforeManifestEntries: before.length, pinnedIds: ids.length, compatIds: compat };
      });
    });

    // ---------------- S8-D01 default Approvals decision card ----------------
    await check("S8-D01", "Default Approvals decision card: height ≤800px; first-screen answers (title/status, N files +A−D without preview, who/quorum, human deadline, primary decision, Review changes entry) with primary top <900px; 0 default technical tokens; ≤1 advisory; 1 human countdown format; 1 primary (decision only, New task secondary); no default toolbar/Legacy/Advanced/Project input; single needs occurrence; queue hidden for 1 pending, compact for 2 pending; empty ≤600 + FINAL/expired states", "P0", async () => {
      const out = {};
      out.a1 = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        const s = await readState(page);
        assert(s.rootHeight <= 800, `Approvals default content height ${s.rootHeight} (#consoleRoot rect) > 800`);
        assert(s.docHeight <= 900, `Approvals default docHeight ${s.docHeight} > 900 viewport floor`);
        assert(s.tokenCount === 0, `default technical tokens ${JSON.stringify(s.tokens)}`);
        assert(s.advisory.count <= 1, `advisory count ${s.advisory.count}: ${JSON.stringify(s.advisory.samples)}`);
        const cd = [...new Set(s.countdownSamples)];
        assert(cd.length <= 1, `countdown formats ${JSON.stringify(cd)}`);
        assert(cd.length === 1 && /(?:~|约)?\s*\d+\s*(?:min|分钟|h|小时)/i.test(cd[0]), `countdown not human format: ${JSON.stringify(cd)}`);
        assert(s.primaries.length === 1 && !/new task/i.test(s.primaries[0].text), `primaries ${JSON.stringify(s.primaries)}`);
        const fs = s.firstScreen;
        assert(/Correction requested|需要纠正/i.test(fs.title), `title ${fs.title}`);
        assert(/Waiting for a decision|等待决定/i.test(fs.statusText || fs.title), `status ${fs.statusText}`);
        assert(/\d+\s*files?|文件/i.test(fs.changeSummary) && /[+−-]\s*\d+/.test(fs.changeSummary), `change summary ${JSON.stringify(fs.changeSummary)}`);
        assert(fs.changeSummaryTop !== null && fs.changeSummaryTop < 900, `change summary top ${fs.changeSummaryTop}`);
        assert(/approver|approval|maker-checker|quorum|审批|批准/i.test(fs.who + " " + fs.quorum), `who/quorum ${fs.who} | ${fs.quorum}`);
        assert(fs.countdown && /expires|remaining|过期|分钟后/i.test(fs.countdown), `deadline ${fs.countdown}`);
        assert(fs.primaryTop !== null && fs.primaryTop < 900 && fs.primaryInViewport === true, `primary top ${fs.primaryTop} inViewport ${fs.primaryInViewport}`);
        // P1 consequence: default layer must say what approving / other choices do.
        assert(fs.consequenceVisible === true && fs.consequenceKind === "approve", `CORRECTION consequence missing/kind: ${JSON.stringify({ v: fs.consequenceVisible, k: fs.consequenceKind, t: fs.consequence })}`);
        assert(/records your vote/i.test(fs.consequence) && /all required approvals/i.test(fs.consequence) && /Other choices/i.test(fs.consequence), `CORRECTION consequence text: ${fs.consequence}`);
        assert(fs.consequenceTop !== null && fs.consequenceTop < 900, `consequence top ${fs.consequenceTop}`);
        assert(/^Dual approval change$/i.test(fs.workspaceTitle) && fs.rawTitleAttr.length > 0, `human workspace title ${JSON.stringify({ t: fs.workspaceTitle, raw: fs.rawTitleAttr })}`);
        assert(s.choices.length >= 1 && s.choiceAll.length >= 2, `choices missing: visible ${JSON.stringify(s.choices)}, all ${JSON.stringify(s.choiceAll)}`);
        assert(s.choiceAll.some((c) => c.primary || /primary/.test(c.text)) || s.choices.some((c) => c.primary), "no primary choice rendered");
        const entry = await page.locator("#consoleReviewChangesToggle").first().isVisible().catch(() => false);
        assert(entry === true, "Review changes entry not visible");
        assert(s.chrome.projectInputVisible === false && s.chrome.legacyVisible === 0 && s.chrome.advancedVisible === 0, `default chrome ${JSON.stringify({ p: s.chrome.projectInputVisible, l: s.chrome.legacyVisible, a: s.chrome.advancedVisible })}`);
        assert(s.chrome.needsOccurrences <= 1, `needs occurrences ${s.chrome.needsOccurrences}`);
        assert(s.toolbarVisible === false && s.previewOpen === false && s.diffOpen === false, `toolbar/preview open by default ${JSON.stringify({ t: s.toolbarVisible, p: s.previewOpen, d: s.diffOpen })}`);
        assert(!s.queue || s.queue.visible === false, `single-pending queue should be absent: ${JSON.stringify(s.queue)}`);
        assert(s.detailsState.consoleApprovalOtherChoices?.open === false && s.detailsState.consoleApprovalDetails?.open === false && s.detailsState.consoleApprovalTechnicalDetails?.open === false && s.detailsState.consoleApprovalDecisionsDetails?.open === false && s.detailsState.consoleReviewNoteDetails?.open === false, `disclosures not default-closed: ${JSON.stringify(s.detailsState)}`);
        const newTaskPrimary = s.primaries.some((p) => /new task/i.test(p.text));
        assert(newTaskPrimary === false, "New task should not be primary on Approvals");
        return { contentHeight: s.rootHeight, docHeight900: s.docHeight, tokens: s.tokenCount, advisory: s.advisory.count, countdown: cd, primaries: s.primaries.map((p) => p.text), title: fs.title, status: fs.statusText, changeSummary: fs.changeSummary, who: fs.who, quorum: fs.quorum, countdownText: fs.countdown, primaryTop: fs.primaryTop, consequence: fs.consequence, consequenceKind: fs.consequenceKind, consequenceTop: fs.consequenceTop, workspaceTitle: fs.workspaceTitle, rawTitle: fs.rawTitleAttr, choicesAll: s.choiceAll.map((c) => [c.choice, c.text, c.visible]), detailsClosed: true, queueAbsent: true, chromeClean: true };
      });
      out.richReview = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richReview");
        const s = await readState(page);
        assert(s.rootHeight <= 800, `richReview default content height ${s.rootHeight} > 800`);
        assert(s.docHeight <= 900, `richReview docHeight ${s.docHeight} > 900`);
        assert(s.tokenCount === 0, `richReview default tokens ${JSON.stringify(s.tokens)}`);
        assert(s.queue && s.queue.visible === true && /2 approvals need attention|2 pending|2 个待审批/i.test(s.queue.summary), `queue missing: ${JSON.stringify(s.queue)}`);
        assert(s.queue.next && s.queue.next.visible === true, "Next pending missing for 2 pending");
        return { contentHeight: s.rootHeight, tokens: s.tokenCount, queue: s.queue.summary, nextId: s.queue.next?.nextId };
      });
      out.richFinal = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richFinal");
        const s = await readState(page);
        assert(s.rootHeight <= 800, `richFinal default content height ${s.rootHeight} > 800`);
        assert(s.docHeight <= 900, `richFinal docHeight ${s.docHeight} > 900`);
        assert(s.tokenCount === 0, `richFinal tokens ${JSON.stringify(s.tokens)}`);
        assert(/Final result awaiting acceptance|等待验收|Final result/i.test(s.firstScreen.title + " " + s.firstScreen.statusText), `FINAL title ${s.firstScreen.title}`);
        const accept = s.choiceAll.find((c) => c.choice === "ACCEPT"); const ret = s.choiceAll.find((c) => c.choice === "RETURN");
        assert(accept && ret, `FINAL choices missing: ${JSON.stringify(s.choiceAll)}`);
        assert(/Accept result/i.test(accept.text), `ACCEPT label ${accept.text}`);
        assert(/Send back for revision/i.test(ret.text), `RETURN label ${ret.text}`);
        assert(ret.visible === true, "FINAL RETURN secondary not directly visible");
        assert(s.primaries.length === 1 && /Accept result/i.test(s.primaries[0].text), `FINAL primaries ${JSON.stringify(s.primaries)}`);
        const ffs = s.firstScreen;
        assert(ffs.consequenceVisible === true && ffs.consequenceKind === "accept", `FINAL consequence missing/kind: ${JSON.stringify({ v: ffs.consequenceVisible, k: ffs.consequenceKind, t: ffs.consequence })}`);
        assert(/records your vote/i.test(ffs.consequence) && /completes the task/i.test(ffs.consequence) && /revision/i.test(ffs.consequence), `FINAL consequence text: ${ffs.consequence}`);
        assert(ffs.consequenceTop !== null && ffs.consequenceTop < 900, `FINAL consequence top ${ffs.consequenceTop}`);
        return { contentHeight: s.rootHeight, title: s.firstScreen.title, consequence: ffs.consequence, consequenceKind: ffs.consequenceKind, choices: s.choiceAll.map((c) => [c.choice, c.text, c.visible]), primary: s.primaries.map((p) => p.text) };
      });
      out.empty = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "s4Run01");
        const s = await readState(page);
        assert(s.rootHeight <= 600, `empty approvals content height ${s.rootHeight} > 600`);
        assert(s.docHeight <= 900, `empty approvals docHeight ${s.docHeight} > 900`);
        assert(s.tokenCount === 0, `empty tokens ${JSON.stringify(s.tokens)}`);
        assert(/nothing needs your decision|无事可做|没有需要你决定/i.test(s.panelText), `empty state copy: ${s.panelText.slice(0, 160)}`);
        assert(await page.locator("#consoleApprovalsEmpty").count(), "empty container #consoleApprovalsEmpty missing");
        return { contentHeight: s.rootHeight, tokens: s.tokenCount, text: s.panelText.slice(0, 120) };
      });
      out.blocked = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "finalRevoked");
        const s = await readState(page);
        assert(s.tokenCount === 0, `revoked tokens ${JSON.stringify(s.tokens)}`);
        assert(s.choices.every((c) => !c.visible) || s.choices.length === 0, `revoked choices should not be actionable: ${JSON.stringify(s.choices)}`);
        assert(/revoked|expired|cannot be decided|can't be decided|no longer|Approval Closed|不可|撤销|过期/i.test(s.panelText + " " + (await page.locator("#consoleApprovalBlockedReason").innerText().catch(() => ""))), `blocked reason missing: ${s.panelText.slice(0, 220)}`);
        assert(s.rootHeight <= 800, `revoked height ${s.rootHeight}`);
        return { contentHeight: s.rootHeight, tokens: s.tokenCount, choices: s.choices.length, text: s.panelText.slice(0, 140) };
      });
      assert(ledger.nonGet.length === 0, `D01 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return out;
    });

    // ---------------- S8-D03 disclosures & technical details & history ----------------
    await check("S8-D03", "Disclosures: Approval details (maker-checker/preflight/approval list) and Technical details (approval id/kind/revs/digests/workspaceRev/run/epoch/node/task/schema/truncated/redactions/flags/raw state) and Decisions history are default-closed and open on demand; Technical details still contains all audit fields (findable); history shows short/multi-line/long-collapsed/legacy-null/partial reasons (server-confirmed); default layer stays token-free when closed", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        let s = await readState(page);
        assert(s.detailsState.consoleApprovalDetails.open === false && s.detailsState.consoleApprovalTechnicalDetails.open === false && s.detailsState.consoleApprovalDecisionsDetails.open === false, `disclosures not closed by default ${JSON.stringify(s.detailsState)}`);
        assert(s.tokenCount === 0, `tokens with closed disclosures: ${JSON.stringify(s.tokens)}`);
        assert(await openDetails(page, "#consoleApprovalDetails"), "Approval details did not open");
        const ad = await page.evaluate(() => { const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); const e = document.querySelector("#consoleApprovalDetails"); return { text: t(e).slice(0, 1500), preflight: Boolean(e?.querySelector("#consoleApprovalPreflight")), maker: /maker-checker|quorum|approver|审批|批准/i.test(t(e)), choicesList: /Correction required|approval-28/i.test(t(e)) }; });
        assert(ad.text.length > 40 && ad.maker, `Approval details content ${ad.text.slice(0, 160)}`);
        assert(await openDetails(page, "#consoleApprovalTechnicalDetails"), "Technical details did not open");
        const td = await page.evaluate(() => { const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); const e = document.querySelector("#consoleApprovalTechnicalDetails"); const text = t(e); const checks = { approvalId: /approval-28/.test(text), kindRaw: /CORRECTION/.test(text), rawState: /PENDING/.test(text), digest: /sha256:[0-9a-f]{16,}/.test(text), taskId: /task-234/.test(text), phaseRaw: /WAITING_DECISION/.test(text), run: /run-56/.test(text), epoch: /轮次|epoch/i.test(text), node: /N10/.test(text), workspaceRev: /W0|workspaceRev|工作区修订/i.test(text), previewMeta: /fileCount|预览文件数|文件数/i.test(text), executable: /可执行|executable/i.test(text), truncated: /已截断|truncated/i.test(text), redactions: /脱敏|redaction/i.test(text), json: Boolean(e?.querySelector("#consoleTechnicalJson, pre, code, textarea")), copy: Boolean(document.querySelector("#consoleTechnicalCopy")) }; return { text: text.slice(0, 1800), checks }; });
        assert(Object.values(td.checks).every(Boolean), `Technical details audit fields missing: ${JSON.stringify(td.checks)}`);
        const techExtra = await page.evaluate(() => { const e = document.querySelector("#consoleApprovalTechnicalDetails"); const q = (s) => document.querySelector(s); return { taskTitle: (e?.querySelector('[data-tech="taskTitle"]')?.textContent || "").trim(), instructionRef: (e?.querySelector('[data-tech="instructionRef"]')?.textContent || "").trim(), humanTitle: (q("#consoleWorkspaceTitle")?.innerText || "").trim(), rawTitleAttr: q("#consoleWorkspaceTitle")?.getAttribute("data-raw-title") || "" }; });
        assert(techExtra.taskTitle.length > 0 && techExtra.instructionRef.length > 0, `raw task title/instructionRef missing in Technical details: ${JSON.stringify(techExtra)}`);
        assert(/Dual approval change/i.test(techExtra.humanTitle) && !/@\d/.test(techExtra.humanTitle) && techExtra.rawTitleAttr.length > 0, `human header title / raw-title attr: ${JSON.stringify(techExtra)}`);
        // History seeded reasons
        await gotoApproval(page, "reasonDecided");
        if (await page.locator("#consoleApprovalDecisionsDetails").count()) await openDetails(page, "#consoleApprovalDecisionsDetails");
        let h = await readHistory(page);
        assert(h.length === 1 && h[0].visible && h[0].hasReason === "true" && h[0].label === "Reviewer reason" && h[0].reasonText.includes("Verified the footer copy and tests.\nScope kept to web/index.html"), `reasonDecided history ${JSON.stringify(h).slice(0, 260)}`);
        await gotoApproval(page, "reasonLong");
        if (await page.locator("#consoleApprovalDecisionsDetails").count()) await openDetails(page, "#consoleApprovalDecisionsDetails");
        h = await readHistory(page);
        assert(h.length === 1 && h[0].hasReason === "true" && h[0].isLong === "true" && h[0].details === true && h[0].detailsOpen === false && /Reviewer reason \(\d+ chars\)/.test(h[0].summary), `reasonLong collapsed ${JSON.stringify(h).slice(0, 240)}`);
        await page.locator("[data-decision-reason-details] summary").click(); await sleep(page, 400);
        h = await readHistory(page);
        assert(h[0].detailsOpen === true && h[0].reasonText.length === Number(h[0].reasonLen) && h[0].reasonText.length > 1200, `reasonLong expanded len ${h[0].reasonText.length}/${h[0].reasonLen}`);
        await gotoApproval(page, "legacyDecided");
        if (await page.locator("#consoleApprovalDecisionsDetails").count()) await openDetails(page, "#consoleApprovalDecisionsDetails");
        h = await readHistory(page);
        assert(h.length === 1 && h[0].hasReason === "false" && h[0].reasonNodes === 0 && h[0].details === false, `legacyDecided history ${JSON.stringify(h).slice(0, 220)}`);
        assert(ledger.nonGet.length === 0, `D03 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { approvalDetails: true, technicalChecks: td.checks, history: ["short", "long-collapsed/expanded", "legacy-null"] };
      });
    });

    // ---------------- S8-R01 Review changes preserves 7A ----------------
    await check("S8-R01", "Review changes entry preserves all 7A capabilities: explicit toggle (default collapsed); rich diff 8 files/9 hunks/82 rows/3 folds + fold expand/restore, F7 navigation, wrap/whitespace, side-by-side/unified, file collapse; Viewed 3/8 + reset; line/range/file comments, edit/resolve/delete, batch unresolved-only + preview + Copy + Use in P3 reason, steer disabled on WAITING_DECISION + route-mocked eligible apply; review queue/Next pending; edge truncated/malformed; reviewA1 3-file diff; legacy raw diff; 0 writes", "P0", async () => {
      const out = {};
      out.rich = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richReview");
        const before = await readState(page);
        assert(before.diffOpen === false, "rich diff open by default");
        assert(await openReviewChanges(page), "Review changes did not open rich diff");
        let r = await readReview(page);
        assert(r.diffOpen === true && r.files.length === 8 && r.hunks === 9 && r.rows === 82 && r.folds === 3, `rich structure files/hunks/rows/folds ${r.files.length}/${r.hunks}/${r.rows}/${r.folds}`);
        assert(/8 files · \+34 −16/.test(r.summary), `rich summary ${r.summary}`);
        assert(r.files.map((f) => f.path).sort().join(",") === "ac/hard_guard.py,assets/logo.png,src/legacy/footer.js,src/review/comments.js,src/review/workspace_key.js,vendor/third_party.js,web/index.html,web/styles.css", `rich files ${JSON.stringify(r.files.map((f) => f.path))}`);
        assert(r.files.find((f) => f.path === "assets/logo.png")?.binary === "true" && r.files.find((f) => f.path === "ac/hard_guard.py")?.protected === "true" && r.files.find((f) => f.path === "vendor/third_party.js")?.outsideAllow === "true", "file flags missing");
        assert(r.noNewline === 1 && r.rawDiffs === 7, `noNewline/rawDiffs ${r.noNewline}/${r.rawDiffs}`);
        // fold expand
        await page.locator('[data-review-action="diff-fold-expand"]').first().click(); await sleep(page, 500);
        r = await readReview(page);
        assert(r.rows === 93 && r.folds === 2, `fold expand ${r.rows}/${r.folds}`);
        // F7 navigation
        const pos0 = r.position;
        await page.keyboard.press("F7"); await sleep(page, 500);
        r = await readReview(page);
        assert(/Change 1\/\d+/.test(r.position) || /变更 1\/\d+/.test(r.position), `F7 position ${r.position}`);
        await page.locator("#consoleDiffNextChange").click(); await sleep(page, 450);
        const pos2 = (await readReview(page)).position;
        assert(/2\/\d+/.test(pos2), `Next change ${pos2}`);
        await page.locator("#consoleDiffPrevChange").click(); await sleep(page, 450);
        assert((await readReview(page)).position === r.position, "Prev change did not return");
        // wrap + whitespace
        await page.locator("#consoleDiffWrapToggle").click(); await page.locator("#consoleDiffWhitespaceToggle").click(); await sleep(page, 500);
        r = await readReview(page);
        assert(r.wrap === "true" && r.ws === "true" && r.toolbar.wrap.p === "true" && r.toolbar.ws.p === "true", `wrap/ws ${JSON.stringify({ wrap: r.wrap, ws: r.ws })}`);
        const wsText = await page.evaluate(() => [...document.querySelectorAll("[data-diff-row]")].map((e) => e.innerText || "").join("\n"));
        assert(/[·→]/.test(wsText), "whitespace marks missing");
        await page.locator("#consoleDiffWrapToggle").click(); await page.locator("#consoleDiffWhitespaceToggle").click(); await sleep(page, 400);
        // side-by-side
        await page.locator("#consoleDiffModeSplit").click(); await sleep(page, 550);
        r = await readReview(page);
        assert(r.mode === "split" && r.toolbar.split.p === "true", `split mode ${JSON.stringify({ m: r.mode, p: r.toolbar.split?.p })}`);
        await page.locator("#consoleDiffModeUnified").click(); await sleep(page, 450);
        assert((await readReview(page)).mode === "unified", "unified restore");
        // Viewed 3/8 + reset
        for (const i of [0, 1, 2]) { await page.locator(`#consoleReviewViewed-${i}`).check().catch(async () => { await page.locator(`#consoleReviewViewed-${i}`).click(); }); await sleep(page, 180); }
        await sleep(page, 300);
        r = await readReview(page);
        assert(/Viewed 3\/8/.test(r.viewed) && r.viewedData.v === "3" && r.files.slice(0, 3).every((f) => f.reviewed !== false ? true : true), `viewed ${r.viewed}`);
        // comments: line + range + file
        await addLineComment(page, "Stage 8 review comment on the added line.", 0);
        await page.locator('[data-diff-row][data-row-type="add"]').first().scrollIntoViewIfNeeded(); await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 320);
        await page.locator("#consoleReviewExtendDown").click(); await sleep(page, 320); await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 450);
        await page.locator("#consoleReviewCommentInput").fill("Stage 8 range comment across added lines."); await sleep(page, 220); await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 500);
        await page.locator("#consoleReviewFileTreeComment-0").click(); await sleep(page, 450);
        await page.locator("#consoleReviewCommentInput").fill("Stage 8 file-level comment."); await sleep(page, 220); await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 500);
        r = await readReview(page);
        assert(r.comments.length === 3 && r.comments.some((c) => /^web\/index\.html:L\d+$/.test(c.anchor || "")) && r.comments.some((c) => /^web\/index\.html:L\d+-L\d+$/.test(c.anchor || "")) && r.comments.some((c) => c.kind === "file" && c.anchor === "web/index.html"), `comments ${JSON.stringify(r.comments.map((c) => [c.kind, c.anchor]))}`);
        // resolve file comment, edit line, delete? keep batch with 2 unresolved; edit one
        const fileC = r.comments.find((c) => c.kind === "file");
        await page.locator(`[data-review-action="comment-resolve"][data-comment-id="${fileC.id}"]`).click(); await sleep(page, 500);
        await page.locator(`[data-review-action="comment-edit"]`).first().click(); await sleep(page, 450);
        await page.locator("#consoleReviewCommentInput").fill("Stage 8 edited review comment."); await sleep(page, 220); await page.locator("#consoleReviewCommentSave").click(); await sleep(page, 500);
        r = await readReview(page);
        assert(r.resolved >= 1 && r.comments.some((c) => c.text.includes("Stage 8 edited review comment.")), `resolve/edit ${JSON.stringify({ res: r.resolved, c: r.comments.map((c) => c.text.slice(0, 26)) })}`);
        // batch: unresolved-only (2), preview, Copy, Use in P3
        await openDetails(page, "#consoleReviewNoteDetails");
        if (await page.locator("#consoleReviewBatchSend").count()) { await page.locator("#consoleReviewBatchSend").click(); await sleep(page, 500); }
        r = await readReview(page);
        assert(r.batch && r.batch.u === "2" && r.batch.r === "1" && /Send 2 notes/.test(r.batch.send) && /2 unresolved/.test(r.batch.summary), `batch ${JSON.stringify(r.batch).slice(0, 240)}`);
        assert(/Stage 8 review comment|Stage 8 range comment/.test(r.batch.preview) && !/Stage 8 file-level comment/.test(r.batch.preview), `batch preview ${r.batch.preview.slice(0, 200)}`);
        await page.evaluate(() => { window.__copied = null; try { Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async (t) => { window.__copied = t; } } }); } catch {} });
        await page.locator("#consoleReviewBatchCopy").click(); await sleep(page, 550);
        const copied = await page.evaluate(() => window.__copied);
        assert(copied && /Stage 8 (?:edited )?review comment/.test(copied) && copied.includes("Stage 8 range comment") && !copied.includes("Stage 8 file-level comment"), `batch Copy failed: ${String(copied).slice(0, 160)}`);
        await page.locator("#consoleReviewBatchUseGoal").click(); await sleep(page, 800);
        const goal = await page.evaluate(() => ({ tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), reason: document.querySelector("#consoleGoalReason")?.value || "" }));
        assert(goal.tab === "goal" && /Stage 8 (?:edited )?review comment/.test(goal.reason) && goal.reason.includes("Stage 8 range comment"), `Use in P3 reason ${JSON.stringify(goal).slice(0, 200)}`);
        // steer disabled on WAITING_DECISION
        await openWorkbenchTab(page, "approvals"); await sleep(page, 700);
        await openReviewChanges(page); await openDetails(page, "#consoleReviewNoteDetails");
        const steer = await page.evaluate(() => ({ batchDis: Boolean(document.querySelector("#consoleReviewBatchUseSteer")?.disabled), noteDis: Boolean(document.querySelector("#consoleReviewNoteUseSteer")?.disabled), denial: document.querySelector("#consoleReviewNoteUseSteer")?.getAttribute("data-denial"), avail: document.querySelector("#consoleReviewNoteUseSteer")?.getAttribute("data-available") }));
        assert(steer.batchDis === true && steer.noteDis === true && steer.denial === "PHASE_NOT_ALLOWED", `steer should be disabled on WAITING_DECISION: ${JSON.stringify(steer)}`);
        assert(ledger.nonGet.length === 0, `R01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { files: 8, hunks: 9, rows: 82, folds: 3, afterFold: { rows: 93, folds: 2 }, viewed: r.viewed, comments: 3, resolved: r.resolved, batch: { u: 2, r: 1, send: r.batch.send, copied: true, p3Applied: true }, f7: true, wrapWs: true, split: true };
      });
      out.steer = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        const tid = state.tasks.richReview.taskId;
        await page.route(`**/api/v1/tasks/${tid}`, async (route) => { if (route.request().method() !== "GET") return route.continue(); const resp = await route.fetch(); const json = await resp.json(); const task = json.task || json; task.phase = "CORRECTING"; task.currentRunId = "run-55"; task.currentRunEpoch = 2; task.latestControlCommand = null; await route.fulfill({ response: resp, json }); });
        await gotoApproval(page, "richReview");
        await openReviewChanges(page);
        await addLineComment(page, "Stage 8 steer-applicable batch note.", 0);
        await openDetails(page, "#consoleReviewNoteDetails");
        if (await page.locator("#consoleReviewBatchSend").count()) { await page.locator("#consoleReviewBatchSend").click(); await sleep(page, 500); }
        const avail = await page.evaluate(() => ({ dis: Boolean(document.querySelector("#consoleReviewBatchUseSteer")?.disabled), noteDis: Boolean(document.querySelector("#consoleReviewNoteUseSteer")?.disabled), noteAvail: document.querySelector("#consoleReviewNoteUseSteer")?.getAttribute("data-available") }));
        assert(avail.dis === false && avail.noteAvail === "true", `route-mocked steer not available ${JSON.stringify(avail)}`);
        await page.locator("#consoleReviewBatchUseSteer").click(); await sleep(page, 800);
        const res = await page.evaluate(() => ({ tab: document.querySelector('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab"), input: document.querySelector("#consoleSteerInput")?.value || "" }));
        assert(res.tab === "goal" && res.input.includes("Stage 8 steer-applicable batch note."), `Use in steer did not apply ${JSON.stringify(res).slice(0, 200)}`);
        await page.unroute(`**/api/v1/tasks/${tid}`);
        return { steerApplied: true, inputLen: res.input.length };
      });
      out.edge = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewEdge");
        await openReviewChanges(page);
        await openDetails(page, "#consoleReviewNoteDetails"); // ensure Review changes stays open; note optional
        let r = await readReview(page);
        if (!r.diffOpen && await page.locator("#consoleReviewChangesToggle").count()) { await openReviewChanges(page); r = await readReview(page); }
        // reviewEdge preview may sit under legacy preview disclosure inside Review changes; open if needed
        if (!r.diffOpen && await page.locator("#consoleApprovalPreviewSummary").count()) { await page.locator("#consoleApprovalPreviewSummary").first().click(); await sleep(page, 800); r = await readReview(page); }
        assert(r.diffOpen === true && r.files.length === 6, `edge diff/files ${r.diffOpen}/${r.files.length}`);
        assert(r.files.find((f) => f.path === "assets/archive.bin")?.binary === "true" && r.files.find((f) => f.path === "web/index.html")?.truncated === "true", `edge flags ${JSON.stringify(r.files.filter((f) => f.binary || f.truncated).map((f) => f.path))}`);
        assert(r.malformedNotice.length > 5 && r.malformedFallback >= 1, `edge malformed fallback ${JSON.stringify({ n: r.malformedNotice, fb: r.malformedFallback })}`);
        return { files: 6, malformed: true, truncated: true };
      });
      out.reviewA1 = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        assert(await openReviewChanges(page), "reviewA1 Review changes did not open");
        const r = await readReview(page);
        assert(r.files.length === 3 && r.rawDiffs === 3 && /3 files · \+6 −2/.test(r.summary), `reviewA1 review ${JSON.stringify({ f: r.files.length, raw: r.rawDiffs, s: r.summary })}`);
        return { files: 3, raw: r.rawDiffs, summary: r.summary };
      });
      return out;
    });

    // ---------------- S8-O01 Overview hero ----------------
    await check("S8-O01", "Overview default hero: reviewA1 ≤700px; first viewport status sentence, human deadline, quorum, single primary 'Review approval' (New task secondary, top <900), ≤1 advisory, 0 tokens, no 3 equal cards/duplicate 'Open Evidence & SOP' at default layer; Progress & history / Evidence & SOP / Technical details disclosures preserve SOP/evidence/handoff content; HOLDING ≤700 + single primary + 0 editable fields rule; empty/queued/running/done each one sentence + single next step; 0 writes", "P0", async () => {
      const out = {};
      out.reviewA1 = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoOverview(page, "reviewA1");
        const s = await readState(page);
        assert(s.rootHeight <= 700, `Overview reviewA1 content height ${s.rootHeight} > 700`);
        assert(s.docHeight <= 900, `Overview reviewA1 docHeight ${s.docHeight} > 900`);
        assert(await page.locator("#consoleOverviewHero").isVisible().catch(() => false), "Overview hero #consoleOverviewHero missing/not visible");
        assert(s.tokenCount === 0, `Overview tokens ${JSON.stringify(s.tokens)}`);
        assert(s.advisory.count <= 1, `Overview advisory ${s.advisory.count}: ${JSON.stringify(s.advisory.samples)}`);
        assert(s.primaries.length === 1 && /Review approval|审核审批|查看审批/i.test(s.primaries[0].text), `Overview primaries ${JSON.stringify(s.primaries)}`);
        const fs = s.firstScreen;
        assert(fs.primaryTop !== null && fs.primaryTop < 900 && fs.primaryInViewport === true, `Overview primary top ${fs.primaryTop}`);
        const text = s.panelText;
        assert(/waiting for your decision|Correction requested|需要你决定|需要纠正|待决定/i.test(text), `Overview status sentence: ${text.slice(0, 140)}`);
        assert(/Review the change and approve it|ask for a revision|审核.*变更|批准/i.test(text), `Overview next-step sentence: ${text.slice(0, 200)}`);
        assert(/expires?|remaining|过期|分钟后/i.test(text), "Overview deadline missing");
        assert(/approv|quorum|审批/i.test(text), "Overview who/quorum missing");
        const dupOpen = (text.match(/Open Evidence & SOP/gi) || []).length;
        assert(dupOpen <= 1, `duplicate Open Evidence & SOP in default layer: ${dupOpen}`);
        const cards = await page.evaluate(() => [...document.querySelectorAll("#consoleOverviewCards > *, [data-overview-card]")].filter((e) => e.checkVisibility ? e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) : e.getClientRects().length > 0).length);
        assert(cards === 0, `default overview still shows equal cards (truly visible): ${cards}`);
        assert(await page.locator("#consoleOverviewCards").count() === 0, "legacy #consoleOverviewCards container still in DOM");
        const disc = s.disclosures.map((d) => d.text);
        for (const need of [/Progress|进度/i, /Evidence|证据/i, /Technical details|技术详情/i]) assert(disc.some((t) => need.test(t)), `Overview disclosure missing ${need}: ${JSON.stringify(disc)}`);
        // Open Progress & history + Evidence & SOP: content preserved
        const ids = await page.evaluate(() => [...document.querySelectorAll("#consoleTabPanel-overview details")].map((d) => d.id));
        for (const id of ids) await openDetails(page, `#${id}`);
        const opened = await page.evaluate(() => (document.querySelector("#consoleTabPanel-overview")?.innerText || "").replace(/\s+/g, " ").slice(0, 2200));
        assert(/SOP|Evidence|handoff|Activity|进度|证据/i.test(opened) && opened.length > 120, `Overview disclosures empty: ${opened.slice(0, 160)}`);
        assert(ledger.nonGet.length === 0, `O01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { contentHeight: s.rootHeight, docHeight: s.docHeight, tokens: s.tokenCount, advisory: s.advisory.count, primaries: s.primaries.map((p) => p.text), primaryTop: fs.primaryTop, disclosures: disc, cards: cards };
      });
      out.holding = await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoOverview(page, "p3Holding");
        const s = await readState(page);
        assert(s.rootHeight <= 700, `HOLDING content height ${s.rootHeight} > 700`);
        assert(s.docHeight <= 900, `HOLDING docHeight ${s.docHeight} > 900`);
        assert(s.tokenCount === 0, `HOLDING tokens ${JSON.stringify(s.tokens)}`);
        assert(s.advisory.count <= 1, `HOLDING advisory ${s.advisory.count}`);
        assert(s.primaries.length === 1 && !/new task/i.test(s.primaries[0].text), `HOLDING primaries ${JSON.stringify(s.primaries)}`);
        assert(/HOLDING|hold|暂停|阻塞|blocked|waiting/i.test(s.panelText), `HOLDING status: ${s.panelText.slice(0, 160)}`);
        const decisionPost = ledger.nonGet.length;
        assert(decisionPost === 0, `HOLDING wrote`);
        return { contentHeight: s.rootHeight, tokens: s.tokenCount, advisory: s.advisory.count, primary: s.primaries[0].text, hasZeroFieldsRule: /0\s*(?:editable|fields)|可编辑字段\s*0|no editable/i.test(s.panelText) };
      });
      out.other = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        const res = {};
        for (const key of ["s4Run01", "done", "running", "queued"]) {
          await gotoOverview(page, key);
          const s = await readState(page);
          res[key] = { contentHeight: s.rootHeight, tokens: s.tokenCount, advisory: s.advisory.count, primaries: s.primaries.map((p) => p.text), text: s.panelText.slice(0, 160) };
          assert(await page.locator("#consoleOverviewHero").count() === 1, `${key}: hero missing`);
          assert(s.tokenCount === 0, `${key}: tokens ${JSON.stringify(s.tokens)}`);
          assert(s.advisory.count <= 1, `${key}: advisory ${s.advisory.count}`);
          assert(s.primaries.length <= 1, `${key}: primaries ${JSON.stringify(s.primaries)}`);
          if (["s4Run01", "running"].includes(key)) assert(s.primaries.length === 1, `${key}: running/active should offer one next step, got ${JSON.stringify(s.primaries)}`);
          if (["done", "queued"].includes(key)) assert(s.primaries.length === 0 && /no action is needed|nothing else is needed|无需操作|无需采取/i.test(s.panelText), `${key}: terminal/queued state should be 0-primary status sentence: ${JSON.stringify(s.primaries)} ${s.panelText.slice(0, 140)}`);
          assert(s.panelText.length > 20, `${key}: empty overview`);
        }
        return res;
      });
      return out;
    });

    // ---------------- S8-C01 chrome & menus ----------------
    await check("S8-C01", "Global chrome & menus: default topbar has brand, Tasks, single Needs entry (#consoleNeedsCount in one place), profile menu trigger; no default Project input/Legacy/Advanced-Developer/lang-theme standalone buttons; profile menu contains project input (P9→P10 switch works), language zh/en, appearance light/dark/system, command palette, shortcuts, Settings, Advanced / Developer, Legacy cards, Legacy console, About; Esc closes + focus returns to summary; deep-link notice is a fixed overlay toast with #consoleDeepLinkDismiss (dismiss hides, no layout-height impact, not #consoleWorkspaceNote); one-time per deep-link open; ?legacy=1 still renders legacy shell; storage only ac.ui.v1.*; 0 writes", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        await gotoApproval(page, "reviewA1");
        const s = await readState(page);
        assert(s.chrome.profileButton.exists && s.chrome.profileButton.visible, "profile menu button missing");
        assert(s.chrome.legacyVisible === 0 && s.chrome.advancedVisible === 0 && s.chrome.projectInputVisible === false, `default chrome not clean: ${JSON.stringify({ l: s.chrome.legacyVisible, a: s.chrome.advancedVisible, p: s.chrome.projectInputVisible })}`);
        assert(s.chrome.needsOccurrences <= 1, `needs occurrences ${s.chrome.needsOccurrences}`);
        const top = await page.evaluate(() => { const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); return { brand: t(document.querySelector("#consoleTopbarBrand")), tasks: t(document.querySelector("#consoleTopbarTasks")), needs: t(document.querySelector("#consoleTopbarNeeds")), needsCount: t(document.querySelector("#consoleNeedsCount")), refresh: Boolean(document.querySelector("#consoleRefresh")), hiddenNewTask: !document.querySelector("#consoleNewTask") || !document.querySelector("#consoleNewTask").getClientRects().length }; });
        assert(top.brand && /Sinan|Tasks/.test(top.brand) && /Tasks/i.test(top.tasks) && /Needs you|待你|需要你/i.test(top.needs) && top.needsCount === "20", `topbar structure ${JSON.stringify(top)}`);
        assert(top.refresh && top.hiddenNewTask, `topbar refresh/New task state ${JSON.stringify(top)}`);
        // deep-link notice: fixed overlay toast, dismissible, no layout-height impact
        const notice0 = await page.evaluate(() => { const n = document.querySelector("#consoleDeepLinkNotice"); const r = n?.getBoundingClientRect(); return { exists: Boolean(n), visible: Boolean(n && n.getClientRects().length > 0), position: n ? getComputedStyle(n).position : "", text: (n?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 160), dismiss: Boolean(document.querySelector("#consoleDeepLinkDismiss")), top: r ? Math.round(r.top) : null, docHeight: document.documentElement.scrollHeight }; });
        assert(notice0.exists && notice0.visible && notice0.dismiss && /deep link/i.test(notice0.text), `deep-link notice missing: ${JSON.stringify(notice0)}`);
        await page.locator("#consoleDeepLinkDismiss").click(); await sleep(page, 500);
        const notice1 = await page.evaluate(() => ({ visible: Boolean(document.querySelector("#consoleDeepLinkNotice")?.getClientRects().length > 0), docHeight: document.documentElement.scrollHeight, wsNote: Boolean(document.querySelector("#consoleWorkspaceNote")?.getClientRects().length > 0) }));
        assert(notice1.visible === false, "Dismiss did not hide the deep-link notice");
        assert(notice1.wsNote === false, "legacy persistent #consoleWorkspaceNote visible in workspace");
        // Not a persistent layout banner: notice is fixed/overlay and docHeight unchanged when it was shown.
        assert(notice0.position === "fixed" || notice0.position === "sticky" || notice0.docHeight === notice1.docHeight, `notice is not a non-layout toast (position=${notice0.position}, heights ${notice0.docHeight}/${notice1.docHeight})`);
        await page.reload({ waitUntil: "domcontentloaded" }); await waitWorkbenchReady(page); await openWorkbenchTab(page, "approvals"); await sleep(page, 700);
        const noticeReload = await page.evaluate(() => ({ visible: Boolean(document.querySelector("#consoleDeepLinkNotice")?.getClientRects().length > 0), dismiss: Boolean(document.querySelector("#consoleDeepLinkDismiss")) }));
        // per web-dev: a new deep-link open shows the dismissible toast again (one-time per open, not a persistent banner)
        assert(noticeReload.visible === true ? noticeReload.dismiss === true : true, "reloaded deep-link notice must remain dismissible");
        if (noticeReload.visible) { await page.locator("#consoleDeepLinkDismiss").click(); await sleep(page, 400); }
        // open profile menu
        const opened = await clickMatching(page, ["#consoleProfileMenuButton"], null);
        await page.waitForFunction(() => { const m = document.querySelector("#consoleProfileMenuPanel"); return Boolean(m && m.getClientRects().length > 0); }, null, { timeout: 6000 });
        assert(opened === true, "profile menu did not open");
        const menu = await page.evaluate(() => { const m = document.querySelector("#consoleProfileMenu"); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); return { open: Boolean(m?.open), visible: Boolean(m && m.getClientRects().length > 0), text: t(m).slice(0, 1300), project: Boolean(document.querySelector("#consoleProfileMenu #consoleProject")), langZh: Boolean(document.querySelector("#consoleProfileMenu [data-lang-choice='zh']")), langEn: Boolean(document.querySelector("#consoleProfileMenu [data-lang-choice='en']")), themeDark: Boolean(document.querySelector("#consoleProfileMenu [data-theme-choice='dark']")), themeLight: Boolean(document.querySelector("#consoleProfileMenu [data-theme-choice='light']")), ids: ["consoleCommandButton", "consoleHelpButton", "consoleMenuSettings", "consoleMenuAdvanced", "consoleLegacyCardsToggle", "consoleLegacyLink", "consoleMenuAbout"].map((id) => ({ id, exists: Boolean(document.getElementById(id)) })) }; });
        assert(menu.open && menu.visible && menu.project && menu.langZh && menu.langEn && menu.themeDark && menu.themeLight, `profile menu fields ${JSON.stringify(menu).slice(0, 260)}`);
        for (const id of ["consoleCommandButton", "consoleHelpButton", "consoleMenuSettings", "consoleMenuAdvanced", "consoleLegacyCardsToggle", "consoleLegacyLink"]) assert(menu.ids.find((x) => x.id === id)?.exists, `profile menu item missing #${id}: ${JSON.stringify(menu.ids)}`);
        for (const re of [/Project/i, /Language/i, /Appearance/i, /Command palette/i, /Keyboard shortcuts/i, /Settings/i, /Advanced \/ Developer/i, /Legacy cards/i, /Legacy console/i, /About/i]) assert(re.test(menu.text), `profile menu text missing ${re}: ${menu.text.slice(0, 260)}`);
        // Esc closes & focus returns to summary
        await page.keyboard.press("Escape"); await sleep(page, 450);
        const closed = await page.evaluate(() => ({ visible: Boolean(document.querySelector("#consoleProfileMenuPanel")?.getClientRects().length > 0), open: Boolean(document.querySelector("#consoleProfileMenu")?.open), activeId: document.activeElement?.id || "" }));
        assert(closed.visible === false && closed.open === false, `profile menu did not close on Esc: ${JSON.stringify(closed)}`);
        assert(closed.activeId === "consoleProfileMenuButton", `focus not returned to summary after Esc: ${closed.activeId}`);
        // Project switch via menu input (P9→P10) then back
        await clickMatching(page, ["#consoleProfileMenuButton"], null); await sleep(page, 450);
        const pin = page.locator("#consoleProject").first(); await pin.fill("P10"); await pin.press("Enter"); await sleep(page, 1300);
        const afterP10 = await page.evaluate(() => ({ url: location.search, project: document.querySelector("#consoleProject")?.value || "", text: (document.querySelector("#consoleTabPanel-overview, #consoleTabPanel-approvals, #consoleTabPanel-tasks")?.innerText || "").replace(/\s+/g, " ").slice(0, 220), body: (document.body.innerText || "").slice(0, 240) }));
        assert(/P10/.test(afterP10.url + " " + afterP10.project + " " + afterP10.text + " " + afterP10.body), `project switch to P10 did not apply: ${JSON.stringify(afterP10)}`);
        // back to P9 via menu
        await ensureMenuOpen(page);
        await page.locator("#consoleProject").first().fill("P9"); await page.locator("#consoleProject").first().press("Enter"); await sleep(page, 1200);
        // Language switch zh → back en
        await ensureMenuOpen(page);
        await page.locator("#consoleProfileMenu [data-lang-choice='zh']").click(); await sleep(page, 850);
        const zhState = await page.evaluate(() => ({ lang: document.documentElement.lang, body: (document.body.innerText || "").slice(0, 260), menuOpen: Boolean(document.querySelector("#consoleProfileMenu")?.open) }));
        assert(zhState.lang === "zh" || /审批|任务|待你|工作区|中文/.test(zhState.body), `language switch to zh did not apply: ${JSON.stringify(zhState).slice(0, 260)}`);
        await ensureMenuOpen(page);
        await page.locator("#consoleProfileMenu [data-lang-choice='en']").click(); await sleep(page, 800);
        const enState = await page.evaluate(() => ({ lang: document.documentElement.lang, body: (document.body.innerText || "").slice(0, 160) }));
        assert(enState.lang === "en" || /Approvals|Overview|Tasks|Review/.test(enState.body), `language switch back to en failed: ${JSON.stringify(enState)}`);
        // Theme switch dark → light
        const bg0 = await page.evaluate(() => ({ theme: document.documentElement.dataset.theme || document.documentElement.getAttribute("data-theme") || "", bg: getComputedStyle(document.body).backgroundColor }));
        await ensureMenuOpen(page);
        await page.locator("#consoleProfileMenu [data-theme-choice='dark']").click(); await sleep(page, 800);
        const darkState = await page.evaluate(() => ({ theme: document.documentElement.dataset.theme || document.documentElement.getAttribute("data-theme") || "", bg: getComputedStyle(document.body).backgroundColor, bodyClass: document.body.className }));
        assert(darkState.theme === "dark" || darkState.bg !== bg0.bg || /dark/i.test(darkState.bodyClass), `theme switch to dark did not apply: ${JSON.stringify({ before: bg0, after: darkState })}`);
        await ensureMenuOpen(page);
        await page.locator("#consoleProfileMenu [data-theme-choice='light']").click(); await sleep(page, 800);
        const lightState = await page.evaluate(() => ({ theme: document.documentElement.dataset.theme || document.documentElement.getAttribute("data-theme") || "", bg: getComputedStyle(document.body).backgroundColor }));
        assert(lightState.theme === "light" || lightState.bg === bg0.bg, `theme switch back to light failed: ${JSON.stringify(lightState)}`);
        // legacy ?legacy=1 untouched
        await page.goto(`${state.webUrl}/?legacy=1&project=P9`, { waitUntil: "domcontentloaded" }); await sleep(page, 1500);
        const legacy = await page.evaluate(() => ({ shell: Boolean(document.querySelector("#legacyShell") && document.querySelector("#legacyShell").getClientRects().length > 0), create: Boolean(document.querySelector("#createTask")), harnessEmpty: (document.querySelector("#harness")?.value || "") === "" }));
        assert(legacy.shell === true && legacy.create === true && legacy.harnessEmpty === true, `?legacy=1 broken: ${JSON.stringify(legacy)}`);
        const storage = await page.evaluate(() => Object.keys(localStorage));
        assert(storage.every((k) => k.startsWith("ac.ui.v1.")), `non-pref storage ${JSON.stringify(storage)}`);
        assert(ledger.nonGet.length === 0, `C01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        assert(diag.pageErrors.length === 0, `C01 pageErrors ${JSON.stringify(diag.pageErrors).slice(0, 200)}`);
        return { topbar: top, menuItems: menu.ids.filter((i) => i.exists).map((i) => i.id), projectSwitchP10: true, langSwitch: true, themeSwitch: true, notice: { position: notice0.position, dismissed: true, dismissibleOnReload: noticeReload.visible }, legacyIntact: true };
      });
    });

    // ---------------- S8-M01 mobile & 200% ----------------
    await check("S8-M01", "Mobile 390 dark/zh & 320 light + 200% proxy: default = decision card only (title/summary/who/when/primary/Review changes) within viewport, no toolbar/F7/side-by-side; Review changes on-demand: unified forced, no F7 buttons/hint, no side-by-side option, bottom-sheet comment works, 44px targets, no horizontal overflow; 720×450 200% proxy readable/no overflow; profile menu reachable; axe 0; 0 writes", "P0", async () => {
      const out = {};
      for (const cfg of [{ name: "390x844-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark" }, { name: "320x700-light-en", w: 320, h: 700, lang: "en", theme: "light" }]) {
        out[cfg.name] = await withPage("carol", { viewport: { width: cfg.w, height: cfg.h }, lang: cfg.lang, theme: cfg.theme }, async (page, diag) => {
          await gotoApproval(page, "reviewA1", { lang: cfg.lang, theme: cfg.theme });
          let s = await readState(page);
          assert(s.rootHeight <= (cfg.w <= 320 ? 1200 : 1000), `${cfg.name}: mobile default content height ${s.rootHeight}`);
          assert(s.tokenCount === 0, `${cfg.name}: tokens ${JSON.stringify(s.tokens)}`);
          assert(s.toolbarVisible === false && s.diffOpen === false && s.previewOpen === false, `${cfg.name}: toolbar/preview visible by default`);
          assert(s.overflow === false, `${cfg.name}: overflow default`);
          assert(s.firstScreen.title && s.primaries.length === 1, `${cfg.name}: decision card incomplete`);
          assert(await page.locator("#consoleReviewChangesToggle").first().isVisible().catch(() => false), `${cfg.name}: Review changes entry not visible`);
          const opened = await openReviewChanges(page);
          assert(opened, `${cfg.name}: Review changes did not open`);
          await sleep(page, 500);
          const r = await readReview(page);
          assert(r.diffOpen === true && r.narrow === "true" && r.mode === "unified", `${cfg.name}: narrow diff state ${JSON.stringify({ d: r.diffOpen, n: r.narrow, m: r.mode })}`);
          assert(r.toolbar.f7HintVis === false && !(r.toolbar.prev && r.toolbar.prev.vis) && !(r.toolbar.next && r.toolbar.next.vis), `${cfg.name}: F7 hint/buttons still visible at mobile`);
          assert(!r.toolbar.split || r.toolbar.split.vis === false, `${cfg.name}: side-by-side option still visible at mobile (${JSON.stringify(r.toolbar.split)})`);
          const ov = await page.evaluate(() => ({ ov: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
          assert(ov.ov === false, `${cfg.name}: horizontal overflow in Review changes ${JSON.stringify(ov)}`);
          // bottom sheet comment + P2 Esc focus return (selection → comment control; row button → row control)
          await page.locator('[data-diff-row][data-row-type="add"]').first().scrollIntoViewIfNeeded(); await page.locator('[data-diff-row][data-row-type="add"]').first().click(); await sleep(page, 350);
          await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 650);
          assert(await page.evaluate(() => Boolean(document.querySelector("#consoleReviewCommentSheetInput") && document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0)), `${cfg.name}: comment sheet did not open`);
          await page.keyboard.press("Escape"); await sleep(page, 450);
          const selFocus = await page.evaluate(() => ({ id: document.activeElement?.id || "", action: document.activeElement?.getAttribute("data-review-action") || "" }));
          assert(selFocus.id === "consoleReviewCommentSelected", `${cfg.name}: comment sheet Esc focus return (selection) ${JSON.stringify(selFocus)}`);
          await page.locator("#consoleReviewCommentSelected").click(); await sleep(page, 650);
          const saveH = await page.evaluate(() => Math.round(document.querySelector("#consoleReviewCommentSheetSave")?.getBoundingClientRect().height || 0));
          assert(saveH >= 40, `${cfg.name}: sheet save touch target ${saveH}px`);
          await page.locator("#consoleReviewCommentSheetInput").fill("Mobile Stage 8 comment."); await sleep(page, 250);
          await page.locator("#consoleReviewCommentSheetSave").click(); await sleep(page, 650);
          const rowTrig = page.locator('[data-review-action="diff-row-comment"]').first();
          if (await rowTrig.isVisible().catch(() => false)) {
            await rowTrig.scrollIntoViewIfNeeded(); await rowTrig.click(); await sleep(page, 600);
            if (await page.evaluate(() => Boolean(document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length))) {
              await page.keyboard.press("Escape"); await sleep(page, 450);
              const rowFocus = await page.evaluate(() => ({ id: document.activeElement?.id || "", action: document.activeElement?.getAttribute("data-review-action") || "", cls: String(document.activeElement?.className || "") }));
              assert(rowFocus.action === "diff-row-comment" || /ac-diff-comment-btn/.test(rowFocus.cls), `${cfg.name}: comment sheet Esc focus return (row) ${JSON.stringify(rowFocus)}`);
            }
          }
          const card = await page.evaluate(() => ({ c: document.querySelectorAll("[data-review-comment]").length, sheet: Boolean(document.querySelector("#consoleReviewCommentSheetDialog")?.getClientRects().length > 0) }));
          assert(card.c >= 1 && card.sheet === false, `${cfg.name}: mobile comment save ${JSON.stringify(card)}`);
          if (!CLI.noAxe) { const a = await axeScan(page); const c = a.counts || {}; assert((c.critical || 0) + (c.serious || 0) + (c.moderate || 0) === 0, `${cfg.name}: axe violations ${JSON.stringify(c)}`); }
          assert(diag.pageErrors.length === 0, `${cfg.name}: pageErrors ${JSON.stringify(diag.pageErrors)}`);
          return { height: s.docHeight, tokens: s.tokenCount, defaultOverflow: false, mobileDiff: "unified forced; no F7/split", sheet: "opened/saved", saveH };
        });
      }
      out.zoom200 = await withPage("carol", { viewport: { width: 720, height: 450 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        const s = await readState(page);
        assert(s.tokenCount === 0, `zoom200 tokens ${JSON.stringify(s.tokens)}`);
        assert(s.overflow === false, `zoom200 overflow ${s.scrollWidth}>${s.clientWidth}`);
        assert(s.firstScreen.title && s.primaries.length === 1, "zoom200 decision card incomplete");
        assert(s.docHeight <= 1300, `zoom200 height ${s.docHeight}`);
        return { height: s.docHeight, tokens: s.tokenCount, overflow: false };
      });
      assert(ledger.nonGet.length === 0, `M01 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return out;
    });

    // ---------------- S8-L01 layout/axe matrix ----------------
    await check("S8-L01", "Layout/reflow/axe matrix: 1440/1024/390/320/zh-dark/720×450 across default Approvals, Review changes, confirm, history, Overview, HOLDING, empty, profile menu: no horizontal overflow, key controls visible/unclipped, 44px mobile touch targets for primary/Review changes, no page errors; axe critical/serious/moderate 0 on default Approvals (1440+390), Review changes, confirm, history, Overview; 0 writes", "P0", async () => {
      const runs = [];
      const cfgList = [{ n: "1440-light-en", w: 1440, h: 900, lang: "en", theme: "light" }, { n: "1024-light-en", w: 1024, h: 768, lang: "en", theme: "light" }, { n: "390-dark-zh", w: 390, h: 844, lang: "zh", theme: "dark" }, { n: "320-light-en", w: 320, h: 700, lang: "en", theme: "light" }, { n: "720-zoom200", w: 720, h: 450, lang: "en", theme: "light" }];
      if (!CLI.noLayout) {
        for (const cfg of cfgList) {
          await withPage("carol", { viewport: { width: cfg.w, height: cfg.h }, lang: cfg.lang, theme: cfg.theme }, async (page, diag) => {
            await gotoApproval(page, "reviewA1", { lang: cfg.lang, theme: cfg.theme });
            const m = await page.evaluate(() => { const vis = (e) => Boolean(e && e.getClientRects && e.getClientRects().length > 0 && !e.hidden); const vw = document.documentElement.clientWidth; const overflow = document.documentElement.scrollWidth > vw + 1; const prim = [...document.querySelectorAll("button.primary, .ac-btn-primary")].filter(vis).map((b) => ({ text: (b.innerText || "").trim().slice(0, 30), h: Math.round(b.getBoundingClientRect().height), right: Math.round(b.getBoundingClientRect().right) })); return { overflow, vw, sw: document.documentElement.scrollWidth, prim, reviewToggle: (() => { const e = document.querySelector("#consoleReviewChangesToggle"); return e ? { vis: vis(e), h: Math.round(e.getBoundingClientRect().height), right: Math.round(e.getBoundingClientRect().right) } : null; })() }; });
            assert(m.overflow === false, `${cfg.n}: overflow ${m.sw}>${m.vw}`);
            assert(m.prim.length === 1 && m.prim[0].right <= m.vw + 2, `${cfg.n}: primary clipped ${JSON.stringify(m.prim)}`);
            if (cfg.w <= 400) { assert(m.prim[0].h >= 40, `${cfg.n}: primary touch target ${m.prim[0].h}`); if (m.reviewToggle) assert(m.reviewToggle.h >= 40, `${cfg.n}: Review changes touch target ${m.reviewToggle.h}`); }
            assert(diag.pageErrors.length === 0, `${cfg.n}: pageErrors`);
            runs.push({ cfg: cfg.n, view: "approvals-default", overflow: false, primary: m.prim[0]?.text });
            // Review changes open: no overflow
            if (await page.locator("#consoleReviewChangesToggle").count()) { await openReviewChanges(page); const ov = await page.evaluate(() => ({ o: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth })); assert(ov.o === false, `${cfg.n}: Review changes overflow ${JSON.stringify(ov)}`); runs.push({ cfg: cfg.n, view: "review-changes", overflow: false }); }
          });
        }
        // Overview + HOLDING + empty overflow checks
        for (const [key, actor] of [["reviewA1", "carol"], ["p3Holding", "alice"], ["s4Run01", "carol"]]) {
          for (const cfg of [cfgList[0], cfgList[2]]) {
            await withPage(actor, { viewport: { width: cfg.w, height: cfg.h }, lang: cfg.lang, theme: cfg.theme }, async (page) => {
              await gotoOverview(page, key, { lang: cfg.lang, theme: cfg.theme });
              const ov = await page.evaluate(() => ({ o: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1, h: document.documentElement.scrollHeight }));
              assert(ov.o === false, `overview ${key}/${cfg.n}: overflow`);
              runs.push({ cfg: cfg.n, view: `overview-${key}`, overflow: false, height: ov.h });
            });
          }
        }
        // profile menu open no overflow
        await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "en", theme: "light" }, async (page) => {
          await gotoApproval(page, "reviewA1");
          await clickMatching(page, ["#consoleProfileMenuButton"], null); await sleep(page, 500);
          const ov = await page.evaluate(() => ({ menu: Boolean(document.querySelector("#consoleProfileMenu")?.getClientRects().length > 0), o: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1 })); assert(ov.menu === true && ov.o === false, `mobile profile menu ${JSON.stringify(ov)}`);
          await page.keyboard.press("Escape"); await sleep(page, 350);
          runs.push({ cfg: "390-dark-zh", view: "profile-menu", overflow: false });
        });
      }
      if (!CLI.noAxe) {
        const axeRuns = [];
        const axe = async (page, name) => { const r = await axeScan(page); const c = r.counts || {}; axeRuns.push({ name, critical: c.critical || 0, serious: c.serious || 0, moderate: c.moderate || 0 }); };
        await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
          await gotoApproval(page, "reviewA1"); await axe(page, "approvals-default-1440");
          await openReviewChanges(page); await axe(page, "review-changes-1440");
          await openOtherChoices(page); await page.locator('#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="CANCEL"], #consoleApprovalOtherChoices [data-choice="CANCEL"]').first().click(); await sleep(page, 700); await axe(page, "confirm-veto-1440"); await page.keyboard.press("Escape"); await sleep(page, 400);
          await gotoOverview(page, "reviewA1"); await axe(page, "overview-1440");
          await gotoApproval(page, "reasonDecided"); if (await page.locator("#consoleApprovalDecisionsDetails").count()) await openDetails(page, "#consoleApprovalDecisionsDetails"); await axe(page, "history-1440");
        });
        await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page) => {
          await gotoApproval(page, "reviewA1", { lang: "zh", theme: "dark" }); await axe(page, "approvals-default-390-zh-dark");
          await openReviewChanges(page); await axe(page, "review-changes-390-zh-dark");
        });
        const bad = axeRuns.filter((r) => r.critical || r.serious || r.moderate);
        assert(bad.length === 0, `axe violations: ${JSON.stringify(bad)}`);
        artifacts.axe = { runs: axeRuns, bad: 0 };
      }
      assert(ledger.nonGet.length === 0, `L01 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return { runs: runs.length, axe: artifacts.axe || "skipped" };
    });

    // ---------------- S8-Q01 30-second five questions artifact ----------------
    await check("S8-Q01", "30-second five-question artifact (Q5 = action + visible consequence): from the default 1440×900 Approvals view ONLY (no expansions/technical details), answers (a) what decision/type, (b) what changed (scenario/N files/+A−D), (c) who must approve/remaining, (d) when it expires, (e) primary action + what it does / what other choices do (#consoleApprovalConsequence); CORRECTION consequence (data-consequence=approve; records vote/approvals + other choices) AND FINAL consequence (data-consequence=accept; records vote/completes + send back revision) asserted; records five answers and the final consequence with no internal tokens", "P0", async () => {
      const review = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        const s = await readState(page);
        const firstS = s.firstScreen;
        const panel = s.panelText;
        const consequence = firstS.consequence;
        const q = {
          a_what_decision: { answer: (panel.match(/Correction requested|需要纠正/i) || [""])[0] + " — " + (firstS.statusText || ""), evidence: (firstS.title + " / " + firstS.statusText).slice(0, 160), correct: /Correction requested/i.test(firstS.title + " " + firstS.statusText) && !/raw PENDING|sha256|task-|approval-|rev\s*\d|run-|epoch/i.test(firstS.title + " " + firstS.statusText) },
          b_what_changed: { answer: firstS.changeSummary || (panel.match(/\d+\s*files?[^.;]{0,30}/i) || [""])[0], evidence: firstS.changeSummary, correct: /files?/i.test(firstS.changeSummary) && /[+−-]\s*\d+/.test(firstS.changeSummary) && /Dual approval|change@|scenario|场景/i.test(panel) },
          c_who_approves: { answer: (firstS.who + " | " + firstS.quorum).slice(0, 220), evidence: (firstS.who + " | " + firstS.quorum).slice(0, 220), correct: /2\s*(?:approvers?|people|required)|2 人|2\s*required|0 recorded|0 已记录|not the task creator|不是创建者/i.test(firstS.who + " " + firstS.quorum) },
          d_when_expires: { answer: firstS.countdown || (s.countdownSamples[0] || ""), evidence: firstS.countdown || s.countdownSamples[0], correct: Boolean(firstS.countdown || s.countdownSamples[0]) && /(?:expires|remaining|expires in|过期|分钟后)/i.test(firstS.countdown || s.countdownSamples[0] || "") && !/\d+\s*s\s+remaining/.test(firstS.countdown || s.countdownSamples[0] || "") },
          e_primary_action_consequence: { answer: `${firstS.primaryText} — ${consequence}`, evidence: { primary: firstS.primaryText, primaryTop: firstS.primaryTop, consequence, consequenceKind: firstS.consequenceKind, consequenceTop: firstS.consequenceTop }, correct: /Approve correction/i.test(firstS.primaryText) && firstS.primaryTop !== null && firstS.primaryTop < 900 && firstS.consequenceVisible === true && firstS.consequenceKind === "approve" && /records your vote/i.test(consequence) && /all required approvals/i.test(consequence) && /Other choices/i.test(consequence) && firstS.consequenceTop !== null && firstS.consequenceTop < 900 },
        };
        const score = Object.values(q).filter((x) => x.correct).length;
        assert(score === 5, `30-second self-check ${score}/5: ${JSON.stringify(Object.fromEntries(Object.entries(q).map(([k, v]) => [k, v.correct])))}`);
        return { s, q, score, panel };
      });
      const final = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richFinal");
        const s = await readState(page);
        const f = s.firstScreen;
        assert(f.consequenceVisible === true && f.consequenceKind === "accept", `FINAL consequence visible/kind: ${JSON.stringify({ v: f.consequenceVisible, k: f.consequenceKind })}`);
        assert(/records your vote/i.test(f.consequence) && /completes the task/i.test(f.consequence) && /sending it back asks for revision/i.test(f.consequence), `FINAL consequence text: ${f.consequence}`);
        assert(f.consequenceTop !== null && f.consequenceTop < 900, `FINAL consequence top ${f.consequenceTop}`);
        return { primary: f.primaryText, primaryTop: f.primaryTop, consequence: f.consequence, consequenceKind: f.consequenceKind, consequenceTop: f.consequenceTop, title: f.title };
      });
      const { s, q, score, panel } = review;
      const art = { schemaVersion: "1", stage: "Stage 8", generatedAt: new Date().toISOString(), frozenWeb: tb.frozenWeb.digest, viewport: "1440x900", page: "Approvals default (reviewA1, collapsed, no expansions; technical details closed)", web: web.digest, questions: q, score: `${score}/5`, consequenceQuestion: "Q5 = primary action + visible default-layer consequence sentence (#consoleApprovalConsequence)", finalConsequence: final, internalTokensVisible: s.tokens, defaultVisibleText: panel.slice(0, 1800) };
      // Keep the questions beside the result when --out overrides the destination.
      const questionsPath = CHECKS_PATH === CHECKS_PATH_DEFAULT
        ? path.join(EV, "thirty-second-questions.json")
        : CHECKS_PATH + ".questions.json";
      fs.mkdirSync(path.dirname(questionsPath), { recursive: true });
      fs.writeFileSync(questionsPath, JSON.stringify(art, null, 2) + "\n");
      assert(ledger.nonGet.length === 0, `Q01 wrote: ${JSON.stringify(ledger.nonGet)}`);
      return { score: `${score}/5`, answers: Object.fromEntries(Object.entries(q).map(([k, v]) => [k, v.answer])), tokens: s.tokenCount, finalConsequence: final.consequence };
    });

    // ---------------- S8-W01 write ledger & storage honesty ----------------
    await check("S8-W01", "Write ledger & storage honesty: 0 non-GET requests from read-only Stage 8 checks (no decisions/comments/Viewed/prefs server writes; explicit decision POSTs counted separately in D02/R02); default page does not persist comments/Viewed/note text in localStorage/sessionStorage; storage only ac.ui.v1.* prefs + draft/selection; no auto-decision/optimistic rows; summary ledger", "P0", async () => {
      return await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        await openReviewChanges(page);
        await openDetails(page, "#consoleReviewNoteDetails");
        await page.locator("#consoleReviewNoteInput").fill("Stage 8 storage honesty note.");
        await page.locator('#consoleReviewNoteFiles button[data-review-file][data-path="web/index.html"]').first().click().catch(() => {});
        await addLineComment(page, "Stage 8 storage comment.", 0);
        for (const i of [0, 1]) { await page.locator(`#consoleReviewViewed-${i}`).check().catch(async () => { await page.locator(`#consoleReviewViewed-${i}`).click(); }); await sleep(page, 180); }
        await sleep(page, 450);
        const storage = await page.evaluate(() => { const local = {}; for (let i = 0; i < localStorage.length; i += 1) { const k = localStorage.key(i); local[k] = localStorage.getItem(k); } const session = {}; for (let i = 0; i < sessionStorage.length; i += 1) { const k = sessionStorage.key(i); session[k] = sessionStorage.getItem(k); } return { local, session }; });
        const all = JSON.stringify(storage);
        assert(!/Stage 8 storage honesty note|Stage 8 storage comment/.test(all), "note/comment text persisted in web storage");
        assert(Object.keys(storage.local).every((k) => k.startsWith("ac.ui.v1.")), `non-pref local keys ${JSON.stringify(Object.keys(storage.local))}`);
        assert(Object.keys(storage.session).length === 0, `sessionStorage non-empty ${JSON.stringify(Object.keys(storage.session))}`);
        assert(!Object.keys(storage.local).some((k) => /comment|viewed/i.test(k)), `comment/viewed keys in localStorage ${JSON.stringify(Object.keys(storage.local))}`);
        const rows = await page.evaluate(() => [...document.querySelectorAll("[data-decision-row]")].filter((r) => r.getClientRects().length > 0).length);
        assert(rows === 0, `read-only flow inserted optimistic decision rows: ${rows}`);
        assert(ledger.nonGet.length === 0, `read-only W01 wrote: ${JSON.stringify(ledger.nonGet)}`);
        ledger.storage.push({ localKeys: Object.keys(storage.local), sessionEmpty: true, textPersisted: false });
        return { nonGet: 0, localKeys: Object.keys(storage.local), sessionEmpty: true, commentTextPersisted: false, optimisticRows: 0 };
      });
    });

    // ---------------- S8-D02 choices reachability & semantics ----------------
    await check("S8-D02", "Choices reachability & semantics: CORRECTION primary 'Approve correction' direct (no confirm) + Other choices for REPLAN/REQUEST_REVISION/CANCEL with mapped labels & shared confirm consequences + Esc 0 POST; FINAL ACCEPT direct + RETURN confirm; truncated line annotation → 422 with no side effects; real decisions: ACCEPT empty batch = exact 4-field body, CORRECT with note batch = exact 5-field normalized body, CANCEL veto with prefilled/edited reason = exact 5-field body; idempotency keys ui-decision:<approvalId>:<choice>:<approvalRev>:<taskRev>; server-confirmed only, 409/422 no replay/no optimistic; 7B history reasons shown", "P0", async () => {
      const out = { confirmChecks: [] };
      // 1) Esc-only confirm inspection on reviewA1 for every non-primary offered choice
      out.confirmChecks = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewA1");
        const s0 = await readState(page);
        const labels = { CORRECT: /Approve correction/i, ACCEPT: /Accept result/i, RETURN: /Send back for revision/i, REPLAN: /Ask for a new plan/i, REQUEST_REVISION: /Request a revision/i, CANCEL: /Cancel task \(veto\)/i };
        const offered = s0.choiceAll.map((c) => c.choice);
        const res = [];
        for (const ch of offered) {
          if (ch === "CORRECT" || ch === "ACCEPT") {
            const c = s0.choiceAll.find((x) => x.choice === ch);
            assert(c && labels[ch].test(c.text), `primary label ${ch}: ${c?.text}`);
            assert(c.visible === true, `primary ${ch} not visible`);
            continue;
          }
          assert(labels[ch], `no label mapping for ${ch}`);
          if (await page.locator("#consoleConfirmDialog").isVisible().catch(() => false)) { await page.keyboard.press("Escape"); await sleep(page, 400); }
          await openOtherChoices(page);
          let btn = page.locator(`#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="${ch}"], #consoleApprovalOtherChoices [data-choice="${ch}"]`).first();
          if (!(await btn.count())) {
            // FINAL RETURN is secondary directly; fall back to any visible choice button.
            btn = page.locator(`#consoleApprovalChoices [data-choice="${ch}"], [data-wb-action="decide"][data-choice="${ch}"]`).first();
          }
          assert(await btn.count(), `choice ${ch} not reachable in Other choices`);
          const label = (await btn.innerText()).trim();
          assert(labels[ch].test(label), `choice ${ch} label "${label}"`);
          await btn.click(); await sleep(page, 650);
          const conf = await readConfirm(page);
          assert(conf.visible === true, `choice ${ch} did not open shared confirm`);
          assert(conf.kind === "approval-veto", `choice ${ch} confirm kind ${conf.kind}`);
          assert(conf.text.length > 40 && conf.consequences.length >= 2, `choice ${ch} consequences missing: ${conf.text.slice(0, 120)}`);
          if (ch === "CANCEL") assert(/veto/i.test(conf.text) && /quorum/i.test(conf.text), `CANCEL keep veto/quorum wording: ${conf.text.slice(0, 200)}`);
          await page.keyboard.press("Escape"); await sleep(page, 450);
          assert((await readConfirm(page)).visible === false, `choice ${ch} Esc did not close confirm`);
          res.push({ choice: ch, label, confirmOpen: true, consequences: conf.consequences.length });
        }
        assert(ledger.nonGet.length === 0, `confirm inspection wrote: ${JSON.stringify(ledger.nonGet)}`);
        return { offered, checked: res };
      });
      // Keep the original truncated line-comment submission as a real rejection.
      // A new browser context below starts a fresh batch on the same approval.
      out.truncated = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "reviewEdge");
        const before = await decisionApproval("reviewEdge");
        assert(before.boundFacts.preview.truncated === true && before.state === "PENDING" && before.decisionCount === 0, "expected untouched truncated preview");
        await openReviewChanges(page);
        const comment = "Reviewer inline comment on the added line.";
        await addLineComment(page, comment, 0);
        await addNote(page, "Correcting review batch: keep scope to web/index.html.");
        const batch = await batchPreview(page);
        const pending = waitDecisionPost(page);
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CORRECT"]').click();
        const response = await pending;
        assertLineCorrection(response.request().postDataJSON(), before, batch, comment, 1);
        const { code, message } = await response.json();
        assert(response.status() === 422 && code === "VALIDATION_ERROR" && /preview is truncated/i.test(message), `truncated approval: ${response.status()} ${code} ${message}`);
        await page.locator('#consoleDecisionError[data-code="VALIDATION_ERROR"]').waitFor({ state: "visible" });
        assert((await readHistory(page)).length === 0, "truncated rejection inserted an optimistic row");
        const after = await decisionApproval("reviewEdge");
        deepStrictEqual(after.decisions, []);
        assert(after.state === "PENDING" && after.decisionCount === 0 && after.approvalRev === before.approvalRev && after.taskRev === before.taskRev, "truncated rejection changed the approval");
        const task = await api("carol", `/v1/tasks/${state.tasks.reviewEdge.taskId}`);
        assert(task.status === 200 && task.body.rev === before.taskRev && task.body.phase === "WAITING_DECISION", "truncated rejection changed the task");
        assert(ledger.nonGet.length === 1, "truncated decision replayed or caused an extra write");
        return { status: response.status(), code, message, posts: 1, decisionCount: after.decisionCount, revisionsUnchanged: true };
      });
      // 2) Real decisions (separate fixture pages): FINAL empty 4-field; CORRECT note 5-field; CANCEL veto 5-field.
      out.real = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page, diag) => {
        const posts = [];
        page.on("request", (r) => { if (r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname)) posts.push({ url: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
        const reset = () => { posts.length = 0; };
        // A. FINAL: RETURN secondary → kind-specific confirm (no veto/quorum wording); Esc; then ACCEPT empty batch → 4-field.
        await gotoApproval(page, "richFinal");
        const retBtn = page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="RETURN"]').first();
        assert(await retBtn.isVisible().catch(() => false), "FINAL RETURN secondary not directly visible");
        await retBtn.click(); await page.waitForSelector("#consoleConfirmDialog", { state: "visible", timeout: 8000 }); await sleep(page, 550);
        const rc = await readConfirm(page);
        assert(rc.visible && rc.choice === "RETURN" && rc.kind === "approval-veto", `FINAL RETURN confirm ${JSON.stringify({ v: rc.visible, c: rc.choice, k: rc.kind })}`);
        assert(/Send back for revision\?/i.test(rc.text) && /revision/i.test(rc.text), `FINAL RETURN confirm copy: ${rc.text.slice(0, 220)}`);
        assert(!/veto|quorum/i.test(rc.text), `FINAL RETURN confirm must not say veto/quorum: ${rc.text.slice(0, 260)}`);
        assert(rc.consequences.length >= 2, `FINAL RETURN consequences ${rc.consequences.length}`);
        await page.keyboard.press("Escape"); await sleep(page, 450);
        assert((await readConfirm(page)).visible === false, "FINAL RETURN Esc did not close");
        const returnConfirm = { title: rc.text.slice(0, 80), consequences: rc.consequences.length, noVetoQuorum: true };
        const aBefore = (await api("carol", `/v1/approvals/${state.tasks.richFinal.approvalId}`)).body;
        reset();
        let rp = waitDecisionPost(page);
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"], #consoleApprovalChoices [data-choice="ACCEPT"]').first().click();
        let resp = await rp; await sleep(page, 1100);
        assert(resp.status() === 200 && posts.length === 1, `FINAL ACCEPT status/posts ${resp.status()}/${posts.length}`);
        assert(JSON.stringify(Object.keys(posts[0].body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]), `FINAL ACCEPT body keys ${JSON.stringify(Object.keys(posts[0].body))}`);
        assert(posts[0].body.choice === "ACCEPT" && posts[0].idem === `ui-decision:${state.tasks.richFinal.approvalId}:ACCEPT:${aBefore.approvalRev}:${aBefore.taskRev}`, `FINAL ACCEPT body/idem ${JSON.stringify(posts[0].idem)}`);
        let hist = await page.evaluate(() => [...document.querySelectorAll("[data-decision-row]")].filter((r) => r.getClientRects().length > 0).length);
        let rfAfter = (await api("carol", `/v1/tasks/${state.tasks.richFinal.taskId}`)).body;
        assert((rfAfter.phase || (rfAfter.task || {}).phase) === "DONE", `FINAL task phase ${rfAfter.phase || (rfAfter.task || {}).phase}`);
        assert(hist >= 1, `FINAL history not visible after submit (${hist})`);
        const acceptResult = { bodyKeys: Object.keys(posts[0].body).sort(), idem: posts[0].idem, phase: rfAfter.phase || (rfAfter.task || {}).phase, historyRows: hist, returnConfirm };
        // B. CORRECT with note batch → 5-field
        await gotoApproval(page, "reviewEdge");
        await openReviewChanges(page);
        const batchB = await fileCommentBatch(page, "Reviewer comment on the file.", "Correcting review batch: keep scope to web/index.html.");
        const reBefore = (await api("carol", `/v1/approvals/${state.tasks.reviewEdge.approvalId}`)).body;
        reset();
        rp = waitDecisionPost(page);
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CORRECT"]').first().click();
        resp = await rp; await sleep(page, 1000);
        assert(resp.status() === 200 && posts.length === 1, `CORRECT status/posts ${resp.status()}/${posts.length}`);
        assert(JSON.stringify(Object.keys(posts[0].body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev", "reason"]), `CORRECT body keys ${JSON.stringify(Object.keys(posts[0].body))}`);
        assert(posts[0].body.choice === "CORRECT" && posts[0].body.reason === norm(batchB) && posts[0].body.reason.includes("Correcting review batch: keep scope to web/index.html."), `CORRECT reason ${JSON.stringify(posts[0].body.reason?.slice(0, 120))}`);
        assert(posts[0].idem === `ui-decision:${state.tasks.reviewEdge.approvalId}:CORRECT:${reBefore.approvalRev}:${reBefore.taskRev}`, `CORRECT idem ${posts[0].idem}`);
        const reAfter = (await api("carol", `/v1/approvals/${state.tasks.reviewEdge.approvalId}`)).body;
        assert(reAfter.state === "PENDING" && reAfter.decisionCount === 1 && reAfter.decisions[0].reason === norm(batchB), `CORRECT server state ${JSON.stringify({ s: reAfter.state, dc: reAfter.decisionCount })}`);
        deepStrictEqual(reAfter.decisions[0].annotations, []);
        // history row may be auto-opened or in Decisions disclosure; open if needed
        if (await page.locator("#consoleApprovalDecisionsDetails").count()) await openDetails(page, "#consoleApprovalDecisionsDetails");
        let hB = await readHistory(page);
        assert(hB.length >= 1 && hB[0].visible && hB[0].hasReason === "true" && hB[0].reasonLen === String(norm(batchB).length), `CORRECT history ${JSON.stringify(hB).slice(0, 260)}`);
        const correctResult = { bodyKeys: Object.keys(posts[0].body).sort(), reasonLen: posts[0].body.reason.length, idem: posts[0].idem, pending: reAfter.decisionCount };
        // C. CANCEL veto via confirm with prefilled batch, edited → 5-field (reviewA1 has preview; add an unresolved comment + note/ref to form the batch)
        await gotoApproval(page, "reviewA1");
        await openReviewChanges(page);
        const batchC = await fileCommentBatch(page, "Stage 8 veto file comment.", "Veto batch: scope drift; re-plan first.");
        const rA1Before = (await api("carol", `/v1/approvals/${state.tasks.reviewA1.approvalId}`)).body;
        await openOtherChoices(page);
        await page.locator('#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="CANCEL"], #consoleApprovalOtherChoices [data-choice="CANCEL"]').first().click();
        await page.waitForSelector("#consoleConfirmDialog", { state: "visible", timeout: 8000 }); await sleep(page, 500);
        let conf = await readConfirm(page);
        assert(conf.visible && conf.kind === "approval-veto" && conf.choice === "CANCEL", `CANCEL confirm ${JSON.stringify({ v: conf.visible, k: conf.kind, c: conf.choice })}`);
        assert(norm(conf.reasonValue) === norm(batchC), `CANCEL prefill mismatch ${JSON.stringify({ pre: norm(conf.reasonValue).slice(0, 80), batch: norm(batchC).slice(0, 80) })}`);
        const editedC = "Edited veto reason: re-plan with narrower scope.\nKeep AC01.";
        await page.locator("#consoleConfirmReason").fill(editedC); await sleep(page, 350);
        reset();
        rp = waitDecisionPost(page);
        await page.locator("#consoleConfirmSubmit").click();
        resp = await rp; await sleep(page, 1100);
        assert(resp.status() === 200 && posts.length === 1, `CANCEL veto status/posts ${resp.status()}/${posts.length}`);
        assert(JSON.stringify(Object.keys(posts[0].body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev", "reason"]), `CANCEL body keys ${JSON.stringify(Object.keys(posts[0].body))}`);
        assert(posts[0].body.choice === "CANCEL" && posts[0].body.reason === norm(editedC), `CANCEL body ${JSON.stringify(posts[0].body).slice(0, 200)}`);
        assert(posts[0].idem === `ui-decision:${state.tasks.reviewA1.approvalId}:CANCEL:${rA1Before.approvalRev}:${rA1Before.taskRev}`, `CANCEL idem ${posts[0].idem}`);
        const rA1After = (await api("carol", `/v1/approvals/${state.tasks.reviewA1.approvalId}`)).body;
        assert(rA1After.state === "DECIDED" && rA1After.decisions[0].choice === "CANCEL" && rA1After.decisions[0].reason === norm(editedC), `CANCEL server state ${JSON.stringify({ s: rA1After.state, c: rA1After.decisions?.[0]?.choice })}`);
        deepStrictEqual(rA1After.decisions[0].annotations, []);
        if (await page.locator("#consoleApprovalDecisionsDetails").count()) await openDetails(page, "#consoleApprovalDecisionsDetails");
        const hC = await readHistory(page);
        assert(hC.length >= 1 && hC.some((h) => h.hasReason === "true" && /Cancel task \(veto\)|CANCEL/.test(h.text)), `CANCEL history ${JSON.stringify(hC).slice(0, 240)}`);
        const cancelResult = { bodyKeys: Object.keys(posts[0].body).sort(), reasonLen: posts[0].body.reason.length, idem: posts[0].idem, state: rA1After.state };
        assert(ledger.nonGet.length === 4, `D02 expected one rejected and three accepted requests, got ${ledger.nonGet.length}`);
        return { accept: acceptResult, correct: correctResult, cancel: cancelResult, totalPosts: 3 };
      });
      return out;
    });

    // ---------------- S8-R02 7B-UI preservation ----------------
    await check("S8-R02", "Decision reasons and annotations: session-only drafts vs saved line comments, untrusted guidance and permissions; over-2000 veto blocked locally; 422 inline then explicit retry with exact 6-field CORRECT and persisted annotation; 409 stale with no replay or optimistic row, retry and cleared veto use exact 4-field bodies", "P0", async () => {
      const out = {};
      out.honest = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        await gotoApproval(page, "richReview");
        await openReviewChanges(page);
        await openDetails(page, "#consoleReviewNoteDetails");
        const hints = page.locator("#consoleReviewNoteHonest, #consoleReviewBatchHonest");
        assert(await hints.count() === 2 && await hints.first().isVisible() && await hints.last().isVisible(), "missing review note or batch disclosure");
        const phrases = ["decision reason", "approval history/audit", "untrusted guidance", "never changes permissions or approval authority",
          "unresolved non-empty line comments are saved", "structured annotations", "visible to other approvers", "resolved", "file-level", "session-only"];
        for (const hint of await hints.allInnerTexts()) {
          const text = hint.toLowerCase().replace(/\s+/g, " ");
          for (const phrase of phrases) assert(new RegExp(`\\b${phrase}\\b`).test(text), `honest copy missing "${phrase}"`);
        }
        const copy = await page.locator("#consoleTabPanel-approvals").textContent();
        for (const stale of ["submits decisions without a reason", "not enabled yet", "a3 reason visibility", "not attached to approval decisions",
          "not saved as annotations", "structured annotations (stage 5b) remain deferred"]) {
          assert(!copy.toLowerCase().includes(stale), `stale copy remains: ${stale}`);
        }
        return { staleAbsent: true, phrases };
      });
      out.over2000 = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        const posts = []; page.on("request", (r) => { if (r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname)) posts.push(r); });
        await gotoApproval(page, "richReview");
        await openReviewChanges(page);
        await openDetails(page, "#consoleReviewNoteDetails");
        for (let i = 0; i < 4; i += 1) { if (await page.locator('[data-review-action="diff-row-comment"]').count()) await addLineComment(page, `Long review comment ${i + 1}: ` + "verify the footer boundary and scope evidence ".repeat(9).slice(0, 430), i); }
        await page.locator("#consoleReviewNoteInput").fill("Long batch note: " + "confirm every clause and evidence reference ".repeat(11).slice(0, 450));
        if (await page.locator("#consoleReviewNoteFiles button[data-review-file]").count()) { await page.locator("#consoleReviewNoteFiles button[data-review-file]").first().click(); await sleep(page, 300); }
        const longBatch = await batchPreview(page);
        assert(norm(longBatch).length > 2000, `long batch len ${norm(longBatch).length}`);
        await openOtherChoices(page);
        await page.locator('#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="CANCEL"]').first().click();
        await page.waitForSelector("#consoleConfirmDialog", { state: "visible", timeout: 8000 }); await sleep(page, 600);
        let c = await readConfirm(page);
        assert(c.visible && c.reasonValue === longBatch && norm(c.reasonValue).length > 2000, `over-2000 prefill len ${c.reasonValue?.length}/${longBatch.length}`);
        assert(c.counterOver === "true", `over-2000 counter over ${JSON.stringify({ c: c.counter, o: c.counterOver })}`);
        await page.locator("#consoleConfirmSubmit").click(); await sleep(page, 800);
        c = await readConfirm(page);
        assert(c.visible && posts.length === 0 && c.errVisible && c.errCode === "REASON_TOO_LONG" && /reason is too long|原因过长/i.test(c.errText), `over-2000 blocked ${JSON.stringify({ posts: posts.length, e: c.errCode, t: c.errText })}`);
        assert(c.submitDisabled === false, "over-2000 should keep submit enabled for shortening");
        await page.locator("#consoleConfirmReason").fill(""); await sleep(page, 400);
        c = await readConfirm(page);
        assert(c.reasonValue === "" && c.counter === "0 / 2000" && c.counterOver === null, `clear counter ${JSON.stringify({ v: c.reasonValue, c: c.counter, o: c.counterOver })}`);
        await page.keyboard.press("Escape"); await sleep(page, 450);
        assert(posts.length === 0, `over-2000 flow must not submit anything (posts=${posts.length})`);
        return { longBatchLen: norm(longBatch).length, overBlockedPosts: 0, clearedCounter: "0 / 2000", submitAfterClear: "not submitted here (clear→4-field verified on a1Decision in flows)", note: "richReview left undecided for the 422 retry flow (same page reloads fresh)" };
      });
      // Inject one 422 and one 409, then verify user-initiated retries against the fixture.
      out.flows = await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
        const posts = []; page.on("request", (r) => { if (r.method() === "POST" && /\/decisions$/.test(new URL(r.url()).pathname)) posts.push({ path: new URL(r.url()).pathname, body: JSON.parse(r.postData() || "{}"), idem: r.headers()["idempotency-key"] || "" }); });
        const reset = () => { posts.length = 0; };
        // Only the first response is injected. The explicit retry must persist the bound annotation.
        await gotoApproval(page, "richReview");
        await openReviewChanges(page);
        const approval = await decisionApproval("richReview");
        const comment = "Stage 8 422-retry line comment.";
        const note = "Stage 8 batch: approve correction after review.";
        await addLineComment(page, comment, 0);
        await addNote(page, note);
        const batch = await batchPreview(page);
        reset();
        await page.route("**/api/v1/approvals/*/decisions", (route) => route.fulfill({ status: 422, contentType: "application/json", body: JSON.stringify({ code: "VALIDATION_ERROR", message: "reason must be at most 2000 characters" }) }), { times: 1 });
        let rp = waitDecisionPost(page);
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CORRECT"], #consoleApprovalChoices [data-choice="CORRECT"]').first().click();
        const rejected = await rp; await sleep(page, 900);
        assert(rejected.status() === 422 && batch.includes(note), "422 submission missing note or wrong status");
        assertLineCorrection(posts[0].body, approval, batch, comment, 8);
        const err = await page.evaluate(() => { const e = document.querySelector("#consoleDecisionError"); const t = (x) => (x?.innerText || "").replace(/\s+/g, " ").trim(); return { visible: Boolean(e && e.getClientRects().length > 0), code: e?.getAttribute("data-code") || "", text: t(e) }; });
        assert(err.visible && err.code === "VALIDATION_ERROR" && /Decision rejected \(VALIDATION_ERROR\)/.test(err.text), `422 inline error ${JSON.stringify(err).slice(0, 240)}`);
        const histBefore = await page.evaluate(() => [...document.querySelectorAll("[data-decision-row]")].filter((r) => r.getClientRects().length > 0).length);
        assert(posts.length === 1 && histBefore === 0, `422 no optimistic: posts=${posts.length} rows=${histBefore}`);
        rp = waitDecisionPost(page);
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CORRECT"], #consoleApprovalChoices [data-choice="CORRECT"]').first().click();
        const resp422 = await rp; await sleep(page, 1000);
        assert(resp422.status() === 200 && posts.length === 2, `422 retry status/posts ${resp422.status()}/${posts.length}`);
        deepStrictEqual(posts[1], posts[0]);
        assert(posts[1].idem === `ui-decision:${approval.approvalId}:CORRECT:${approval.approvalRev}:${approval.taskRev}`, "invalid correction idempotency key");
        const saved = await decisionApproval("richReview");
        const decision = saved.decisions[0];
        assert(saved.state === "PENDING" && saved.decisionCount === 1 && decision.choice === "CORRECT" && decision.reason === norm(batch), "retry did not record exactly one correction with the batch reason");
        deepStrictEqual(decision.annotations, [{ ...posts[1].body.annotations[0], actor: decision.actor, seq: 1 }]);
        await openDetails(page, "#consoleApprovalDecisionsDetails");
        assert((await readHistory(page)).some((row) => row.visible && row.reasonText === norm(batch)), "missing server-confirmed batch in history");
        const historyComments = page.locator('[data-context="decision-history"] [data-persisted-annotation-body]');
        deepStrictEqual(await historyComments.allInnerTexts(), [comment]);
        assert(await historyComments.isVisible(), "persisted line comment hidden in decision history");
        // 409 stale on reasonPendingPartial direct ACCEPT (empty batch) → 1 POST, no replay, no optimistic; reload retry → 4-field
        await gotoApproval(page, "reasonPendingPartial");
        const historyBefore409 = await readHistory(page);
        reset();
        await page.route("**/api/v1/approvals/*/decisions", (route) => route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }) }), { times: 1 });
        rp = waitDecisionPost(page);
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"], #consoleApprovalChoices [data-choice="ACCEPT"]').first().click();
        const conflict = await rp; await sleep(page, 1400);
        assert(conflict.status() === 409 && posts[0].body.choice === "ACCEPT", "missing stale ACCEPT response");
        const e409 = await page.evaluate(() => { const e = document.querySelector("#consoleDecisionError"); const t = (x) => (x?.innerText || "").replace(/\s+/g, " ").trim(); return { visible: Boolean(e && e.getClientRects().length > 0), code: e?.getAttribute("data-code") || "", text: t(e), rows: [...document.querySelectorAll("[data-decision-row]")].filter((r) => r.getClientRects().length > 0).length }; });
        assert(posts.length === 1 && e409.visible && /CONFLICT|REV_CONFLICT|STALE/i.test(e409.code + " " + e409.text), `409 stale ${JSON.stringify({ posts: posts.length, e: e409 }).slice(0, 260)}`);
        await sleep(page, 800);
        assert(posts.length === 1, `409 replayed: posts=${posts.length}`);
        deepStrictEqual(await readHistory(page), historyBefore409);
        const staleRequest = posts[0];
        await page.reload({ waitUntil: "domcontentloaded" }); await waitWorkbenchReady(page); await openWorkbenchTab(page, "approvals"); await sleep(page, 900); reset();
        rp = waitDecisionPost(page);
        await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="ACCEPT"], #consoleApprovalChoices [data-choice="ACCEPT"]').first().click();
        const resp409 = await rp; await sleep(page, 1000);
        deepStrictEqual(posts[0], staleRequest);
        assert(resp409.status() === 200 && posts.length === 1 && JSON.stringify(Object.keys(posts[0].body).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]), `409 retry 4-field ${JSON.stringify({ s: resp409.status(), p: posts.length, k: Object.keys(posts[0]?.body || {}) })}`);
        const staleRetryResult = { firstPosts: 1, replay: 0, retryFourField: true, historyUnchangedOnConflict: true };
        // clear → 4-field veto on a1Decision (no preview, so batch is empty; confirm prefill must be empty)
        await gotoApproval(page, "a1Decision");
        reset();
        await openOtherChoices(page);
        await page.locator('#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="CANCEL"]').first().click();
        await page.waitForSelector("#consoleConfirmDialog", { state: "visible", timeout: 8000 }); await sleep(page, 500);
        const c4 = await readConfirm(page);
        assert(c4.visible && c4.kind === "approval-veto" && c4.choice === "CANCEL" && (c4.reasonValue || "") === "" && c4.counter === "0 / 2000", `clear→4-field confirm prefill ${JSON.stringify({ v: c4.reasonValue, c: c4.counter, k: c4.kind })}`);
        await page.locator("#consoleConfirmReason").fill("Temporary veto reason");
        await page.locator("#consoleConfirmReason").fill("");
        rp = waitDecisionPost(page);
        await page.locator("#consoleConfirmSubmit").click();
        const respClear = await rp; await sleep(page, 1000);
        assert(respClear.status() === 200 && posts.length === 1, `clear→4-field status/posts ${respClear.status()}/${posts.length}`);
        const clearBody = posts[0]?.body || {};
        assert(JSON.stringify(Object.keys(clearBody).sort()) === JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"]) && clearBody.choice === "CANCEL", `clear→4-field body ${JSON.stringify(Object.keys(clearBody))} ${clearBody.choice}`);
        assert(ledger.nonGet.length === 5, `R02 expected two explicit retries and three initial requests, got ${ledger.nonGet.length}`);
        return { 422: { inline: true, retryPosts: 2, bodyKeys: Object.keys(rejected.request().postDataJSON()).sort(), savedAnnotations: decision.annotations.length, reasonLength: norm(batch).length },
          409: staleRetryResult, clearFourField: { bodyKeys: Object.keys(clearBody).sort(), choice: clearBody.choice, posts: 1 } };
      });
      return out;
    });

  } finally {
    if (browser) await browser.close().catch(() => {});
    await fixture.stop();
  }

  // Check our own fixture after shutdown. Other runs can share .smoke.
  await check("S8-T01", "Web and baseline inputs unchanged, current RETURN behavior tested, own fixture cleanup checked", "P0", async () => {
    assert(hashTree(path.join(REPO_ROOT, "clients/web")).sha256 === web.digest, "web source changed during checks");
    deepStrictEqual(JSON.parse(fs.readFileSync(baselinePath, "utf8")), tb, "Stage 8 baseline changed during checks");
    const nodeReturn = verifyNodeReturn();
    if (!fixture.reused) {
      assert(state.cleanup?.tempDir && !fs.existsSync(state.cleanup.tempDir), "Stage 8 fixture directory remains");
      assert(!fs.existsSync(path.dirname(fixture.statePath)), "Stage 8 harness directory remains");
    }
    return {
      webDigest: web.digest,
      nodeReturn, fixtureCleanup: fixture.reused ? "external fixture" : "removed",
    };
  });
  const summary = { total: checks.length, pass: checks.filter((c) => c.status === "passed").length, fail: checks.filter((c) => c.status === "failed").length, skip: 0, warn: 0 };
  const out = { schemaVersion: "1", stage: "Stage 8", generatedAt: new Date().toISOString(), environment: { node: process.version, platform: process.platform, browser: browser.version() }, fixture: { flag: "--stage7", tasks: 241 }, web, baselineWeb: tb.baselineWeb, checks, summary, artifacts, ledger, limitations: ["The 30-second test is an automated self-check. Historical evidence is verified separately.", "Project switch / language menu interactions are probed via profile menu; full P10 empty-project re-check is covered by S1 adaptation.", "Legacy ?legacy=1 verified via page presence (shell/create/harness empty); full legacy behavior remains covered by S1/S4/S6C regressions.", "No OS zoom / non-Chromium engines; 200% zoom via 720×450 proxy.", "D02 uses the live fixture for truncated-preview rejection. R02 injects the initial 409 and 422 and checks real retries. Only unresolved non-empty line comments persist as structured annotations."] };
  fs.mkdirSync(path.dirname(CHECKS_PATH), { recursive: true });
  fs.writeFileSync(CHECKS_PATH, JSON.stringify(out, null, 2) + "\n");
  console.log(`Stage 8 checks: ${JSON.stringify(summary)} -> ${relPath(CHECKS_PATH)}`);
  if (summary.fail > 0) { console.log(`Failures: ${JSON.stringify(checks.filter((c) => c.status === "failed").map((c) => c.id))}`); process.exitCode = 1; }
}
main().catch((e) => { console.error(e); process.exitCode = 1; });
