#!/usr/bin/env node
/*
 * Stage 8 metrics (task-175): before/after comparison against evidence/ui/stage8/baseline.json.
 * Measures default Approvals/Overview heights, default-layer technical tokens, advisories,
 * countdown formats, primary/action counts, chrome/legacy/dev/project presence, mobile F7/
 * side-by-side rendering, axe, and zero-write behavior.
 *
 * Usage: node quality/ui/metrics_stage8.mjs [--pre] [--no-assert]
 *   --pre  : run on the PRE-Stage-8 tree and assert measurements reproduce baseline.json
 *            (script validation; does not assert Stage 8 targets).
 *   default: run on Stage 8 tree; assert targets (≤800/≤700/…, 0 tokens, ≤1 advisory, 1 format,
 *            1 primary, no default legacy/dev/project chrome, no mobile F7/split).
 * Writes .artifacts/ui/stage8/metrics.json.
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, assert, axeScan, launchBrowser, openActorPage, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const EV = path.join(REPO_ROOT, ".artifacts/ui/stage8");
const PRE = process.argv.includes("--pre");
const NO_ASSERT = process.argv.includes("--no-assert");
const baseline = JSON.parse(fs.readFileSync(path.join(HISTORY_UI, "stage8", "baseline.json"), "utf8"));
const baseTargets = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage8.json"), "utf8"));
const sleep = (page, ms) => page.waitForTimeout(ms);
const TOKENS = [
  ["task-id", /\btask-\d+\b/g], ["rev", /\brev\s*\d+\b/gi], ["run-id", /\brun-\d+\b/g], ["epoch", /\bepoch\s*\d+\b/gi],
  ["node-id", /\bnode\s*N\d+\b/gi], ["approval-id", /\bapproval-\d+\b/g], ["sha256", /\bsha256:[0-9a-f]{6,}/gi],
  ["raw PENDING", /\braw\s+PENDING\b/g], ["PENDING(enum)", /\bPENDING\b/g], ["truncated", /\btruncated\b/gi],
  ["schema", /\bschema\b/gi], ["executable", /\bexecutable\b/gi], ["boundDigest", /\bboundDigest\b|bound digest/gi],
  ["previewDigest", /\bpreviewDigest\b|preview digest/gi], ["baselineDigest", /\bbaselineDigest\b|baseline digest/gi],
  ["workspaceRev", /\bworkspaceRev\b/gi], ["A4 revalidate", /A4\s+revalidat/gi], ["SOP action code", /\bstop-new-writes\b/gi],
  ["API enum choice", /\b(?:CORRECT|ACCEPT|RETURN|REPLAN|REQUEST_REVISION|CANCEL)\b/g], ["Approval KIND enum", /Approval\s+(?:CORRECTION|FINAL)\b/g],
  ["SOP projection", /SOP projection/gi],
];
const ADVISORY = /\badvisory\b/gi;
const COUNTDOWN_PATTERNS = [
  ["remaining-seconds", /\b\d+\s*s\s+remaining\b/g], ["expires-in", /\bExpires?\s+in\s+[^.;\n]{1,24}/g], ["expires-remaining", /\b\d+\s*(?:m|h)\s+\d+\s*s?\s*remaining\b/g],
  ["relative-min", /\b(?:expires?\s+)?in\s+\d+\s*m(?:\s+\d+\s*s)?/gi], ["zh-approx", /约\s*\d+\s*(?:分钟|小时|秒)后?过期/g], ["any-remaining", /\b\d+\s*(?:s|sec|seconds?)\s+remaining\b/g],
];
function webDigest() {
  const base = path.join(REPO_ROOT, "clients/web"); const files = [];
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name) || e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else files.push(f); } };
  walk(base); files.sort(); const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); h.update(path.relative(base, f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
}
async function stableHeight(page) { let last = -1; const t0 = Date.now(); while (Date.now() - t0 < 3500) { const h = await page.evaluate(() => document.documentElement.scrollHeight); if (h === last) return h; last = h; await sleep(page, 220); } return last; }
// Document scrollHeight at 1440x900 is floored at 900px by min-height:100vh; content height is
// measured at a 600px-high viewport (scrollHeight == actual content when > 600), then restored.
async function contentAt600(page) { await page.setViewportSize({ width: 1440, height: 600 }); await sleep(page, 320); const h = await page.evaluate(() => document.documentElement.scrollHeight); await page.setViewportSize({ width: 1440, height: 900 }); await sleep(page, 380); return h; }
async function gotoApproval(page, key, opts = {}) {
  const t = state.tasks[key];
  await page.goto(urlFor(state, { project: "P9", task: t.taskId, approval: t.approvalId, lang: opts.lang || "en", theme: opts.theme || "light" }), { waitUntil: "domcontentloaded" });
  await waitWorkbenchReady(page); await openWorkbenchTab(page, "approvals"); await sleep(page, 850);
}
async function gotoOverview(page, key, opts = {}) {
  const t = state.tasks[key];
  await page.goto(urlFor(state, { project: "P9", task: t.taskId, lang: opts.lang || "en", theme: opts.theme || "light" }), { waitUntil: "domcontentloaded" });
  await waitWorkbenchReady(page); await sleep(page, 850);
}
async function audit(page, label, { viewport, lang, theme, key }) {
  return page.evaluate(({ TRaw, CRaw, label, viewport, lang, theme, key }) => {
    const tokenDefs = JSON.parse(TRaw); const cdDefs = JSON.parse(CRaw);
    const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden && getComputedStyle(e).visibility !== "hidden");
    const text = (document.body.innerText || "").replace(/\u00a0/g, " ");
    const titleText = (document.querySelector("#consoleWorkspaceTitle")?.innerText || "").replace(/\s+/g, " ").trim();
    const scanText = titleText ? text.split(titleText).join(" ") : text; // task title is creator-authored content
    const tokens = {};
    for (const [name, src] of tokenDefs) { const m = scanText.match(new RegExp(src, "g")) || []; if (m.length) tokens[name] = { count: m.length, samples: [...new Set(m)].slice(0, 6) }; }
    const advisory = text.match(new RegExp(CRaw.advisory, "g")) || [];
    const countdowns = {};
    const cdMatches = [...text.matchAll(/\bExpires?\s+in\s+~?\d+\s*(?:min|m|h|小时|分钟)[^.;\n]{0,8}|\b\d+\s*s\s+remaining\b|约\s*~?\d+\s*(?:分钟|小时)[^。；\n]{0,6}/gi)].map((m) => m[0].replace(/\s+/g, " ").trim());
    for (const s of cdMatches) countdowns[s] = (countdowns[s] || 0) + 1;
    void cdDefs;
    const visibleButtons = [...document.querySelectorAll("button, [role='button'], a.ac-btn, a.ac-button")].filter(vis).map((b) => ({ id: b.id || "", text: (b.innerText || "").replace(/\s+/g, " ").trim().slice(0, 70), cls: String(b.className || "").slice(0, 70), primary: /primary/.test(String(b.className || "")), inHeader: Boolean(b.closest(".ac-topbar, .ac-workspace-head, header")), inPanel: Boolean(b.closest("#consoleTabPanel-approvals, #consoleTabPanel-overview")), top: Math.round(b.getBoundingClientRect().top) }));
    const primaries = visibleButtons.filter((b) => b.primary);
    const summaryEls = [...document.querySelectorAll("details")].filter(vis);
    const openDetails = [...document.querySelectorAll("details[open]")].filter(vis).map((d) => (d.querySelector("summary")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60));
    const summaryTexts = [...document.querySelectorAll("summary, [data-wb-disclosure] > summary")].filter(vis).map((s) => (s.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60));
    const findVisibleByText = (re) => { const rex = new RegExp(re, "i"); return [...document.querySelectorAll("button, a, summary, [role='button'], [role='menuitem']")].filter(vis).filter((e) => rex.test(e.innerText || "")).map((e) => { const r = e.getBoundingClientRect(); return { text: (e.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60), top: Math.round(r.top), bottom: Math.round(r.bottom), id: e.id || "", visibleInViewport: r.top >= 0 && r.bottom <= window.innerHeight + 2 }; }); };
    const chrome = {
      projectInputVisible: vis(document.querySelector("#consoleProject")), projectInputValue: document.querySelector("#consoleProject")?.value || null,
      projectMenuTrigger: findVisibleByText("^\\s*P9\\b|Project|项目").filter((x) => x.id || /project/i.test(x.text)).slice(0, 4),
      legacyVisible: [...document.querySelectorAll("a, button, [role='menuitem']")].filter(vis).filter((e) => /Legacy cards|Legacy console|打开旧版|旧版控制台/i.test(e.innerText || "")).length,
      advancedVisible: [...document.querySelectorAll("a, button, [role='menuitem']")].filter(vis).filter((e) => /Advanced\s*\/\s*Developer|^Advanced$|^Developer$/i.test((e.innerText || "").trim())).length,
      needsTexts: [...document.querySelectorAll("a, button, nav *, [role='button']")].filter(vis).filter((e) => e.children.length === 0 && /Needs you|待你处理|需要你/i.test(e.innerText || "")).map((e) => (e.innerText || "").replace(/\s+/g, " ").trim().slice(0, 40)).slice(0, 6),
      needsCount: ([...document.querySelectorAll("a, button, nav *, [role='button']")].filter(vis).filter((e) => e.children.length === 0 && /Needs you|待你处理|需要你/i.test(e.innerText || "")).length),
      deepLinkNoteVisible: vis(document.querySelector("#consoleWorkspaceNote")), deepLinkNoteText: (document.querySelector("#consoleWorkspaceNote")?.innerText || "").trim().slice(0, 100),
      legacyShellVisible: vis(document.querySelector("#legacyShell")),
      dialogsVisible: [...document.querySelectorAll("[role='dialog'], [role='alertdialog']")].filter(vis).length,
      menusVisible: [...document.querySelectorAll("[role='menu'], [data-wb-menu]")].filter(vis).length,
    };
    const viewportEls = [...document.querySelectorAll("#consoleTabPanel-approvals *, #consoleTabPanel-overview *, #consoleWorkspaceHead *, .ac-workspace-head *")].filter(vis).map((e) => { const r = e.getBoundingClientRect(); return { tag: e.tagName, id: e.id || "", text: (e.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80), top: Math.round(r.top), bottom: Math.round(r.bottom), h: Math.round(r.height) }; }).filter((x) => x.text && x.top < window.innerHeight && x.bottom > 0);
    const panel = document.querySelector("#consoleTabPanel-approvals, #consoleTabPanel-overview");
    const heading = document.querySelector("#consoleApprovalDetailTitle, #consoleOverviewSummary, #consoleOverviewCurrent, #consoleOverviewHero, #consoleTabHeading-approvals, #consoleTabHeading-overview");
    const reviewEntry = findVisibleByText("Review changes");
    const otherChoices = findVisibleByText("Other choices|其他选择|更多选择");
    return {
      label, viewport, lang, theme, key, url: location.pathname + location.search,
      docHeight: document.documentElement.scrollHeight, scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth,
      rootHeight: Math.round((document.querySelector("#consoleRoot")?.getBoundingClientRect().height || document.documentElement.scrollHeight)),
      tokens, tokenTotal: Object.values(tokens).reduce((a, b) => a + b.count, 0), tokenClasses: Object.keys(tokens),
      advisory: { count: advisory.length, samples: [...new Set(advisory)].slice(0, 4) },
      countdowns, countdownPatternCount: Object.keys(countdowns).length,
      primaries: primaries.map((b) => ({ id: b.id, text: b.text, inHeader: b.inHeader, inPanel: b.inPanel })),
      panelButtons: visibleButtons.filter((b) => b.inPanel).map((b) => ({ id: b.id, text: b.text, primary: b.primary })),
      reviewChangesEntry: reviewEntry, otherChoices,
      chrome, disclosures: summaryTexts, openDetails,
      headerText: (document.querySelector(".ac-workspace-head")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 320),
      panelText: (panel?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 1600),
      firstHeadingText: (heading?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 160),
      firstViewportText: [...new Set(viewportEls.map((x) => x.id || x.text))].slice(0, 40),
      firstViewportHas: {
        titleOrStatus: VIEWPORT_RE.test((document.querySelector("#consoleTabPanel-approvals, #consoleTabPanel-overview")?.innerText || "")),
        summaryFiles: /files?\b|文件/i.test(text), summaryStats: /[+−-]\s*\d+/.test(text),
        who: /approver|approval|maker-checker|quorum|审批|批准/i.test(text), when: /expires?|remaining|过期|分钟后/i.test(text),
        primaryOrReview: primaries.length > 0 || reviewEntry.length > 0,
      },
      toolbarVisible: vis(document.querySelector("#consoleReviewDiffToolbar")),
      previewExpanded: Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open),
      tokenStrings: (() => { const out = {}; for (const [n, re] of tokenDefs) { const m = text.match(new RegExp(re, "g")) || []; if (m.length) out[n] = [...new Set(m)].slice(0, 4); } return out; })(),
    };
    // eslint-disable-next-line no-unreachable
  }, { TRaw: JSON.stringify(TOKENS.map(([n, r]) => [n, r.source])), CRaw: JSON.stringify({ advisory: ADVISORY.source, ...Object.fromEntries(COUNTDOWN_PATTERNS.map(([n, r]) => [n, r.source])) }), label, viewport, lang, theme, key });
}
// VIEWPORT_RE is referenced inside page.evaluate — define via injected script instead.
async function auditPage(page, label, opts) {
  const { viewport, lang, theme, key } = opts;
  await page.evaluate((reSrc) => { window.__S8_VIEWPORT_RE = new RegExp(reSrc); }, "Waiting for a decision|Correction requested|Final result awaiting acceptance|需要决定|等待决定|需要纠正|等待验收|Review approval|审核审批|blocked|Blocked|已完成|DONE|RUNNING|HOLDING");
  const r = await page.evaluate(({ TRaw, CRaw, ADV, label, viewport, lang, theme, key }) => {
    const tokenDefs = JSON.parse(TRaw); const cdDefs = JSON.parse(CRaw);
    const VIEWPORT_RE = window.__S8_VIEWPORT_RE || /./;
    const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden && getComputedStyle(e).visibility !== "hidden");
    const text = (document.body.innerText || "").replace(/\u00a0/g, " ");
    const tokens = {};
    for (const [name, src] of tokenDefs) { const m = text.match(new RegExp(src, "g")) || []; if (m.length) tokens[name] = { count: m.length, samples: [...new Set(m)].slice(0, 6) }; }
    const advisory = text.match(new RegExp(ADV, "g")) || [];
    const countdowns = {};
    for (const [name, src] of cdDefs) { const m = text.match(new RegExp(src, "g")) || []; if (m.length) countdowns[name] = { count: m.length, samples: [...new Set(m)].slice(0, 8) }; }
    const visibleButtons = [...document.querySelectorAll("button, [role='button'], a.ac-btn, a.ac-button")].filter(vis).map((b) => ({ id: b.id || "", text: (b.innerText || "").replace(/\s+/g, " ").trim().slice(0, 70), cls: String(b.className || "").slice(0, 70), primary: /primary/.test(String(b.className || "")), inHeader: Boolean(b.closest(".ac-topbar, .ac-workspace-head, header")), inPanel: Boolean(b.closest("#consoleTabPanel-approvals, #consoleTabPanel-overview")), top: Math.round(b.getBoundingClientRect().top) }));
    const primaries = visibleButtons.filter((b) => b.primary);
    const summaryTexts = [...document.querySelectorAll("summary, [data-wb-disclosure] > summary")].filter(vis).map((s) => (s.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60));
    const openDetails = [...document.querySelectorAll("details[open]")].filter(vis).map((d) => (d.querySelector("summary")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60));
    const findVisibleByText = (re) => { const rex = new RegExp(re, "i"); return [...document.querySelectorAll("button, a, summary, [role='button'], [role='menuitem']")].filter(vis).filter((e) => rex.test(e.innerText || "")).map((e) => { const r = e.getBoundingClientRect(); return { text: (e.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60), top: Math.round(r.top), bottom: Math.round(r.bottom), id: e.id || "", visibleInViewport: r.top >= 0 && r.bottom <= window.innerHeight + 2 }; }); };
    const chrome = {
      projectInputVisible: vis(document.querySelector("#consoleProject")), projectInputValue: document.querySelector("#consoleProject")?.value || null,
      projectMenuTrigger: findVisibleByText("^\\s*P9\\b|Project|项目").filter((x) => x.id || /project|P9/i.test(x.text)).slice(0, 4),
      legacyVisible: [...document.querySelectorAll("a, button, [role='menuitem']")].filter(vis).filter((e) => /Legacy cards|Legacy console|打开旧版|旧版控制台/i.test(e.innerText || "")).length,
      advancedVisible: [...document.querySelectorAll("a, button, [role='menuitem']")].filter(vis).filter((e) => /Advanced\s*\/\s*Developer|^Advanced$|^Developer$/i.test((e.innerText || "").trim())).length,
      needsCount: [...document.querySelectorAll("a, button, nav *, [role='button']")].filter(vis).filter((e) => e.children.length === 0 && /Needs you|待你处理|需要你/i.test(e.innerText || "")).length,
      needsOccurrences: (text.match(/Needs you|待你处理|需要你/g) || []).length,
      needsTexts: [...document.querySelectorAll("a, button, nav *, [role='button']")].filter(vis).filter((e) => e.children.length === 0 && /Needs you|待你处理|需要你/i.test(e.innerText || "")).map((e) => (e.innerText || "").replace(/\s+/g, " ").trim().slice(0, 40)).slice(0, 6),
      deepLinkNoteVisible: vis(document.querySelector("#consoleWorkspaceNote")), deepLinkNoteText: (document.querySelector("#consoleWorkspaceNote")?.innerText || "").trim().slice(0, 100),
      legacyShellVisible: vis(document.querySelector("#legacyShell")),
      dialogsVisible: [...document.querySelectorAll("[role='dialog'], [role='alertdialog']")].filter(vis).length,
      menusVisible: [...document.querySelectorAll("[role='menu'], [data-wb-menu]")].filter(vis).length,
    };
    const panel = document.querySelector("#consoleTabPanel-approvals, #consoleTabPanel-overview");
    const heading = document.querySelector("#consoleApprovalDetailTitle, #consoleOverviewSummary, #consoleOverviewCurrent, #consoleOverviewHero, #consoleTabHeading-approvals, #consoleTabHeading-overview");
    const reviewEntry = findVisibleByText("Review changes");
    const otherChoices = findVisibleByText("Other choices|其他选择|更多选择");
    const panelText = (panel?.innerText || "").replace(/\s+/g, " ").trim();
    return {
      label, viewport, lang, theme, key, url: location.pathname + location.search,
      docHeight: document.documentElement.scrollHeight, scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth,
      rootHeight: Math.round(document.querySelector("#consoleRoot")?.getBoundingClientRect().height || document.documentElement.scrollHeight),
      tokens, tokenTotal: Object.values(tokens).reduce((a, b) => a + b.count, 0), tokenClasses: Object.keys(tokens),
      advisory: { count: advisory.length, samples: [...new Set(advisory)].slice(0, 4) },
      countdowns, countdownPatternCount: Object.keys(countdowns).length,
      primaries: primaries.map((b) => ({ id: b.id, text: b.text, inHeader: b.inHeader, inPanel: b.inPanel })),
      panelButtons: visibleButtons.filter((b) => b.inPanel).map((b) => ({ id: b.id, text: b.text, primary: b.primary })),
      reviewChangesEntry: reviewEntry, otherChoices,
      chrome, disclosures: summaryTexts, openDetails,
      headerText: (document.querySelector(".ac-workspace-head")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 320),
      panelText: panelText.slice(0, 1600), firstHeadingText: (heading?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 160),
      firstViewportHas: {
        titleOrStatus: VIEWPORT_RE.test(panelText || text), summaryFiles: /files?\b|文件/i.test(panelText || text), summaryStats: /[+−-]\s*\d+/.test(panelText || text),
        who: /approver|approval|maker-checker|quorum|审批|批准/i.test(panelText || text), when: /expires?|remaining|过期|分钟后/i.test(text),
        primaryOrReview: primaries.length > 0 || reviewEntry.length > 0,
      },
      firstScreen: (() => {
        const choiceBtns = [...document.querySelectorAll("#consoleApprovalChoices button, #consoleApprovalChoices [data-wb-action='decide']")].filter(vis).map((b) => ({ text: (b.innerText || "").replace(/\s+/g, " ").trim().slice(0, 40), top: Math.round(b.getBoundingClientRect().top), primary: /primary/.test(String(b.className || "")) }));
        const decisionPrimary = choiceBtns.find((b) => b.primary) || choiceBtns[0] || null;
        const panelPrimary = primaries.find((b) => b.inPanel) || null;
        const changeSummaryText = (() => { const direct = document.querySelector("#consoleApprovalChangeSummary, #consoleApprovalSummary, [data-stage8-change-summary]"); if (direct && vis(direct)) return (direct.innerText || "").replace(/\s+/g, " ").trim().slice(0, 120); const m = (panelText || "").match(/\d+\s*files?\b[^.;]{0,40}/i); return m ? m[0] : ""; })();
        const hasStats = /[+−-]\s*\d+/.test(changeSummaryText || "") || (/\d+\s*(?:files?|文件)/i.test(changeSummaryText || "") && /[+−-]\s*\d+/.test(panelText || ""));
        return { choiceCount: choiceBtns.length, decisionPrimaryText: decisionPrimary?.text || "", decisionPrimaryTop: decisionPrimary ? decisionPrimary.top : null, choiceTops: choiceBtns.map((b) => b.top), panelPrimaryText: panelPrimary?.text || "", panelPrimaryTop: panelPrimary ? panelPrimary.top : null, changeSummaryText, changeSummaryStatsVisible: Boolean(changeSummaryText && hasStats) };
      })(),
      toolbarVisible: vis(document.querySelector("#consoleReviewDiffToolbar")),
      previewExpanded: Boolean(document.querySelector("#consoleApprovalPreviewDetails")?.open),
    };
  }, { TRaw: JSON.stringify(TOKENS.map(([n, r]) => [n, r.source])), CRaw: JSON.stringify(COUNTDOWN_PATTERNS.map(([n, r]) => [n, r.source])), ADV: ADVISORY.source, label, viewport, lang, theme, key });
  return r;
}

const fixture = await startFixture({ extraArgs: ["--stage7"] });
const state = fixture.state;
const { browser } = await launchBrowser();
const web = webDigest();
const out = { schemaVersion: "1", stage: "Stage 8", task: "task-175", mode: PRE ? "pre-validation" : "after", generatedAt: new Date().toISOString(), web, baselineWeb: baseline.web, after: {}, baseline: {}, axe: [], requests: { nonGet: [] }, assertions: [], pass: true };
const nonGet = [];
async function withPage(actor, opts, fn) {
  const { context, page } = await openActorPage(browser, state, actor, opts);
  page.on("request", (r) => { if (!["GET", "HEAD", "OPTIONS"].includes(r.method())) nonGet.push({ method: r.method(), path: new URL(r.url()).pathname }); });
  try { return await fn(page); } finally { await context.close().catch(() => {}); }
}
try {
  // 1440 light/en: Approvals default+expanded, Overview, richReview, richFinal, history, empty
  await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
    await gotoApproval(page, "reviewA1");
    out.after.approvalsDefaultA1 = await auditPage(page, "approvals-default-reviewA1", { viewport: "1440x900", lang: "en", theme: "light", key: "reviewA1" });
    out.after.approvalsDefaultA1.contentHeight = await contentAt600(page);
    // open Review changes / preview (if a dedicated entry exists, click it; else legacy summary)
    const entry = page.locator("button, a, summary").filter({ hasText: /Review changes/i }).first();
    if (await entry.count()) { await entry.click(); await sleep(page, 900); }
    else if (await page.locator("#consoleApprovalPreviewSummary").count()) { await page.locator("#consoleApprovalPreviewSummary").click(); await sleep(page, 900); }
    out.after.approvalsExpandedA1 = await auditPage(page, "approvals-review-changes-reviewA1", { viewport: "1440x900", lang: "en", theme: "light", key: "reviewA1" });
    out.after.approvalsExpandedA1Height = await stableHeight(page);
    await gotoOverview(page, "reviewA1");
    out.after.overviewA1 = await auditPage(page, "overview-reviewA1", { viewport: "1440x900", lang: "en", theme: "light", key: "reviewA1" });
    out.after.overviewA1.contentHeight = await contentAt600(page);
    await gotoApproval(page, "richReview");
    out.after.approvalsDefaultRichReview = await auditPage(page, "approvals-default-richReview", { viewport: "1440x900", lang: "en", theme: "light", key: "richReview" });
    out.after.approvalsDefaultRichReview.contentHeight = await contentAt600(page);
    await gotoApproval(page, "richFinal");
    out.after.approvalsDefaultRichFinal = await auditPage(page, "approvals-default-richFinal", { viewport: "1440x900", lang: "en", theme: "light", key: "richFinal" });
    out.after.approvalsDefaultRichFinal.contentHeight = await contentAt600(page);
    await gotoApproval(page, "reasonDecided");
    out.after.approvalsDecidedHistory = await auditPage(page, "approvals-decided-reasonDecided", { viewport: "1440x900", lang: "en", theme: "light", key: "reasonDecided" });
    await gotoApproval(page, "s4Run01");
    out.after.approvalsEmpty = await auditPage(page, "approvals-empty", { viewport: "1440x900", lang: "en", theme: "light", key: "s4Run01" });
    out.after.approvalsEmpty.contentHeight = await contentAt600(page);
    await gotoOverview(page, "s4Run01");
    out.after.overviewEmpty = await auditPage(page, "overview-empty", { viewport: "1440x900", lang: "en", theme: "light", key: "s4Run01" });
    out.after.overviewEmpty.contentHeight = await contentAt600(page);
  });
  await withPage("alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
    await gotoOverview(page, "p3Holding");
    out.after.overviewHolding = await auditPage(page, "overview-holding", { viewport: "1440x900", lang: "en", theme: "light", key: "p3Holding" });
    out.after.overviewHolding.contentHeight = await contentAt600(page);
  });
  await withPage("carol", { viewport: { width: 1024, height: 768 }, lang: "en", theme: "light" }, async (page) => {
    await gotoApproval(page, "reviewA1");
    out.after.approvalsDefault1024 = await auditPage(page, "approvals-default-1024", { viewport: "1024x768", lang: "en", theme: "light", key: "reviewA1" });
  });
  // 390 dark/zh: default + Review changes (mobile) + overview; mobile F7/split must be absent in Review changes
  await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page) => {
    await gotoApproval(page, "reviewA1", { lang: "zh", theme: "dark" });
    out.after.approvalsDefault390ZhDark = await auditPage(page, "approvals-default-390-zh-dark", { viewport: "390x844", lang: "zh", theme: "dark", key: "reviewA1" });
    const entry = page.locator("button, a, summary").filter({ hasText: /Review changes|查看变更|审查变更/i }).first();
    if (await entry.count()) { await entry.click(); await sleep(page, 1000); }
    out.after.mobilePreview = await page.evaluate(() => {
      const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden);
      const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
      const ids = ["consoleDiffPrevChange", "consoleDiffNextChange", "consoleDiffModeSplit", "consoleDiffNarrowHint", "consoleDiffF7Hint", "consoleReviewDiffToolbar"];
      const res = {}; for (const id of ids) { const e = document.getElementById(id); res[id] = { exists: Boolean(e), visible: vis(e), text: t(e).slice(0, 70) }; }
      res.f7HintVisible = [...document.querySelectorAll("*")].filter((e) => vis(e) && /F7|Shift\+F7/.test(e.innerText || "") && e.children.length === 0).length;
      res.splitVisible = vis(document.getElementById("consoleDiffModeSplit"));
      res.f7ButtonsVisible = [document.getElementById("consoleDiffPrevChange"), document.getElementById("consoleDiffNextChange")].filter(vis).length;
      res.toolbarButtonCount = document.querySelectorAll("#consoleReviewDiffToolbar button").length;
      res.narrowForced = document.querySelector("#consoleReviewDiff")?.getAttribute("data-narrow-forced") || null;
      res.reviewOpen = Boolean(document.querySelector("#consoleReviewDiff"));
      res.overflow = document.documentElement.scrollWidth > document.documentElement.clientWidth + 1;
      return res;
    });
    out.after.approvalsExpanded390Height = await stableHeight(page);
    await gotoOverview(page, "reviewA1", { lang: "zh", theme: "dark" });
    out.after.overview390ZhDark = await auditPage(page, "overview-390-zh-dark", { viewport: "390x844", lang: "zh", theme: "dark", key: "reviewA1" });
  });
  await withPage("carol", { viewport: { width: 320, height: 700 }, lang: "en", theme: "light" }, async (page) => {
    await gotoApproval(page, "reviewA1");
    out.after.approvalsDefault320 = await auditPage(page, "approvals-default-320", { viewport: "320x700", lang: "en", theme: "light", key: "reviewA1" });
  });
  // axe: default Approvals, Overview, Review changes (desktop), mobile default, history
  const axeRuns = [];
  await withPage("carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" }, async (page) => {
    await gotoApproval(page, "reviewA1");
    let r = await axeScan(page); axeRuns.push({ name: "approvals-default-1440", counts: r.counts, bad: (r.counts.critical || 0) + (r.counts.serious || 0) + (r.counts.moderate || 0) });
    const entry = page.locator("button, a, summary").filter({ hasText: /Review changes/i }).first();
    if (await entry.count()) { await entry.click(); await sleep(page, 900); }
    r = await axeScan(page); axeRuns.push({ name: "review-changes-1440", counts: r.counts, bad: (r.counts.critical || 0) + (r.counts.serious || 0) + (r.counts.moderate || 0) });
    await gotoOverview(page, "reviewA1");
    r = await axeScan(page); axeRuns.push({ name: "overview-1440", counts: r.counts, bad: (r.counts.critical || 0) + (r.counts.serious || 0) + (r.counts.moderate || 0) });
    await gotoApproval(page, "reasonDecided");
    r = await axeScan(page); axeRuns.push({ name: "history-1440", counts: r.counts, bad: (r.counts.critical || 0) + (r.counts.serious || 0) + (r.counts.moderate || 0) });
  });
  await withPage("carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" }, async (page) => {
    await gotoApproval(page, "reviewA1", { lang: "zh", theme: "dark" });
    const r = await axeScan(page); axeRuns.push({ name: "approvals-default-390-zh-dark", counts: r.counts, bad: (r.counts.critical || 0) + (r.counts.serious || 0) + (r.counts.moderate || 0) });
  });
  out.axe = axeRuns;
  out.requests.nonGet = nonGet;
  out.webAfter = webDigest();
  // ----- assertions -----
  const check = (name, ok, detail) => { out.assertions.push({ name, ok: Boolean(ok), detail }); if (!ok) out.pass = false; };
  const A = out.after; const B = baseline.measurements; const T = baseTargets.targets;
  const distinctCountdowns = (v) => [...new Set(Object.values(v.countdowns || {}).flatMap((c) => c.samples || []))];
  if (PRE) {
    check("PRE: Approvals default height reproduces baseline (1487px)", A.approvalsDefaultA1.docHeight === B.approvalsDefaultA1.docHeight, `${A.approvalsDefaultA1.docHeight} vs ${B.approvalsDefaultA1.docHeight}`);
    check("PRE: Overview reviewA1 height reproduces baseline (937px)", A.overviewA1.docHeight === B.overviewA1.docHeight, `${A.overviewA1.docHeight} vs ${B.overviewA1.docHeight}`);
    check("PRE: Overview HOLDING height reproduces baseline (929px)", A.overviewHolding.docHeight === B.overviewHolding.docHeight, `${A.overviewHolding.docHeight} vs ${B.overviewHolding.docHeight}`);
    check("PRE: Approvals default tokens reproduce baseline (17)", A.approvalsDefaultA1.tokenTotal === B.approvalsDefaultA1.tokenTotal, `${A.approvalsDefaultA1.tokenTotal} vs ${B.approvalsDefaultA1.tokenTotal}`);
  } else {
    // Height basis (web-dev + ops confirmed): min-height:100vh floors docHeight@1440x900 at 900px, so content height is #consoleRoot rect height (baseline content height == scrollHeight 1487 since content > viewport). contentHeight@600 is recorded as a cross-check (empty content 395 < 600 floor).
    const RH = (v) => v.rootHeight ?? v.contentHeight;
    check(`Approvals default content height ${RH(A.approvalsDefaultA1)}px (#consoleRoot rect) ≤ ${T.heightsPx.approvalsDefaultA1.max}px (baseline ${T.heightsPx.approvalsDefaultA1.baseline}; docHeight@1440x900=${A.approvalsDefaultA1.docHeight} = viewport floor)`, RH(A.approvalsDefaultA1) <= T.heightsPx.approvalsDefaultA1.max && A.approvalsDefaultA1.docHeight <= 900, { root: RH(A.approvalsDefaultA1), content600: A.approvalsDefaultA1.contentHeight, doc900: A.approvalsDefaultA1.docHeight });
    check(`Overview reviewA1 content height ${RH(A.overviewA1)}px ≤ ${T.heightsPx.overviewReviewA1.max}px (baseline ${T.heightsPx.overviewReviewA1.baseline}; doc900=${A.overviewA1.docHeight})`, RH(A.overviewA1) <= T.heightsPx.overviewReviewA1.max && A.overviewA1.docHeight <= 900, { root: RH(A.overviewA1), content600: A.overviewA1.contentHeight });
    check(`Overview HOLDING content height ${RH(A.overviewHolding)}px ≤ ${T.heightsPx.overviewHolding.max}px (baseline ${T.heightsPx.overviewHolding.baseline})`, RH(A.overviewHolding) <= T.heightsPx.overviewHolding.max, { root: RH(A.overviewHolding), content600: A.overviewHolding.contentHeight });
    check(`Approvals empty content height ${RH(A.approvalsEmpty)}px ≤ ${T.heightsPx.approvalsEmpty.max}px (baseline ${T.heightsPx.approvalsEmpty.baseline})`, RH(A.approvalsEmpty) <= T.heightsPx.approvalsEmpty.max, { root: RH(A.approvalsEmpty), content600: A.approvalsEmpty.contentHeight });
    check(`Approvals richReview (2 pending) content height ${RH(A.approvalsDefaultRichReview)}px ≤ 800px`, RH(A.approvalsDefaultRichReview) <= 800, RH(A.approvalsDefaultRichReview));
    check(`Approvals richFinal (FINAL) content height ${RH(A.approvalsDefaultRichFinal)}px ≤ 800px`, RH(A.approvalsDefaultRichFinal) <= 800, RH(A.approvalsDefaultRichFinal));
    const tokViews = [["approvalsDefaultA1", A.approvalsDefaultA1], ["overviewA1", A.overviewA1], ["overviewHolding", A.overviewHolding], ["approvalsEmpty", A.approvalsEmpty], ["approvalsDefaultRichFinal", A.approvalsDefaultRichFinal], ["approvalsDefault390ZhDark", A.approvalsDefault390ZhDark], ["overview390ZhDark", A.overview390ZhDark], ["approvalsDefault320", A.approvalsDefault320]];
    for (const [name, v] of tokViews) check(`Default technical tokens = 0 on ${name} (baseline had ${B[name]?.tokenTotal ?? "?"})`, v.tokenTotal === 0, `${v.tokenTotal} ${JSON.stringify(v.tokenClasses)}`);
    for (const [name, v] of [["approvalsDefaultA1", A.approvalsDefaultA1], ["overviewA1", A.overviewA1], ["overviewHolding", A.overviewHolding], ["approvalsEmpty", A.approvalsEmpty]]) check(`Advisory ≤ 1 on ${name} (found ${v.advisory.count})`, v.advisory.count <= 1, v.advisory.samples);
    for (const [name, v] of [["approvalsDefaultA1", A.approvalsDefaultA1], ["approvalsDefaultRichReview", A.approvalsDefaultRichReview], ["approvalsDefaultRichFinal", A.approvalsDefaultRichFinal], ["approvalsEmpty", A.approvalsEmpty]]) { const cd = Object.keys(v.countdowns || {}); check(`Distinct countdown renderings = 1 on ${name} (found ${cd.length}: ${JSON.stringify(cd)})`, cd.length <= 1, { distinct: cd }); }
    for (const [name, v] of [["approvalsDefaultA1", A.approvalsDefaultA1], ["approvalsDefaultRichReview", A.approvalsDefaultRichReview], ["approvalsDefaultRichFinal", A.approvalsDefaultRichFinal], ["overviewA1", A.overviewA1], ["overviewHolding", A.overviewHolding]]) check(`Primary action count = 1 and not "+ New task" on ${name} (found ${v.primaries.length}: ${JSON.stringify(v.primaries.map((p) => p.text))})`, v.primaries.length === 1 && !/new task|新建任务/i.test(v.primaries[0]?.text || ""), v.primaries);
    check(`Empty approvals legitimately has 0 primary decision actions (found ${A.approvalsEmpty.primaries.length}: ${JSON.stringify(A.approvalsEmpty.primaries.map((p) => p.text))})`, A.approvalsEmpty.primaries.length === 0, A.approvalsEmpty.primaries);
    // first-screen element-top pins (29 §5.2 + reviewer corrections)
    const fsA = A.approvalsDefaultA1.firstScreen;
    check(`Approvals default: primary decision top < 900px and visible in first viewport (top=${fsA.decisionPrimaryTop}, text="${fsA.decisionPrimaryText}")`, fsA.decisionPrimaryTop !== null && fsA.decisionPrimaryTop < 900, fsA);
    check(`Approvals default: change summary N files +A−D visible without expanding preview (${JSON.stringify(fsA.changeSummaryText)})`, fsA.changeSummaryStatsVisible === true, fsA);
    const fsO = A.overviewA1.firstScreen;
    check(`Overview default: primary "Review approval" top < 900px and visible (top=${fsO.panelPrimaryTop}, text="${fsO.panelPrimaryText}")`, fsO.panelPrimaryTop !== null && fsO.panelPrimaryTop < 900 && /Review approval|查看审批|审核审批/i.test(fsO.panelPrimaryText || ""), fsO);
    const ch = A.approvalsDefaultA1.chrome;
    check("Default chrome: no project input, no legacy links (whole page), no Advanced/Developer, needs occurrences ≤1, persistent deep-link note absent", ch.projectInputVisible === false && ch.legacyVisible === 0 && ch.advancedVisible === 0 && ch.needsOccurrences <= 1 && ch.deepLinkNoteVisible === false, { input: ch.projectInputVisible, legacy: ch.legacyVisible, adv: ch.advancedVisible, needsOccurrences: ch.needsOccurrences, needsTexts: ch.needsTexts, note: ch.deepLinkNoteVisible });
    check("Default Approvals exposes a Review changes entry and does not auto-expand the diff toolbar", A.approvalsDefaultA1.reviewChangesEntry.length >= 1 && A.approvalsDefaultA1.toolbarVisible === false && A.approvalsDefaultA1.previewExpanded === false, { entry: A.approvalsDefaultA1.reviewChangesEntry, toolbar: A.approvalsDefaultA1.toolbarVisible, preview: A.approvalsDefaultA1.previewExpanded });
    check("Approvals richReview (2 pending) does not show raw tokens", A.approvalsDefaultRichReview.tokenTotal === 0, A.approvalsDefaultRichReview.tokenClasses);
    check("Mobile 390 Review changes: no F7 buttons/hint, no side-by-side option, unified/diff open, no overflow", A.mobilePreview.f7ButtonsVisible === 0 && A.mobilePreview.f7HintVisible === 0 && A.mobilePreview.splitVisible === false && A.mobilePreview.reviewOpen === true && A.mobilePreview.overflow === false, A.mobilePreview);
    // (default collapsed mobile was captured in approvalsDefault390ZhDark; assert no default toolbar there)
    const mobDefault = A.approvalsDefault390ZhDark;
    check("Mobile 390 default: no diff toolbar/F7/side-by-side rendered in default layer", mobDefault.toolbarVisible === false && mobDefault.previewExpanded === false, { toolbar: mobDefault.toolbarVisible, preview: mobDefault.previewExpanded });
    const badAxe = out.axe.filter((r) => r.bad > 0);
    check("axe critical/serious/moderate = 0 across default Approvals/Overview/Review changes/history/mobile", badAxe.length === 0, badAxe);
    check("Zero non-GET writes during metrics (read-only navigation/expansion)", nonGet.length === 0, nonGet.slice(0, 6));
  }
  out.assertionsCount = { pass: out.assertions.filter((a) => a.ok).length, total: out.assertions.length };
  fs.mkdirSync(EV, { recursive: true });
  fs.writeFileSync(path.join(EV, PRE ? "metrics.pre-validation.json" : "metrics.json"), JSON.stringify(out, null, 2) + "\n");
  console.log(`metrics${PRE ? " (PRE validation)" : ""}: ${out.assertions.filter((a) => a.ok).length}/${out.assertions.length} pass; web=${web.digest.slice(0, 12)}`);
  for (const a of out.assertions) console.log(`${a.ok ? "PASS" : "FAIL"} ${a.name} :: ${typeof a.detail === "string" ? a.detail : JSON.stringify(a.detail).slice(0, 220)}`);
  if (!out.pass && !NO_ASSERT) process.exitCode = 3;
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}
