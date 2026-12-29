#!/usr/bin/env node
/* Stage 8 baseline (task-175): BEFORE web default-view redesign, on frozen web f726361f.
 * Measures default Approvals/Overview heights, default-layer technical tokens, advisories,
 * countdown formats, actions/primary counts, chrome/legacy/dev/project presence, mobile
 * F7/side-by-side rendering, first-viewport reachability, and captures before screenshots.
 * Read-only; writes evidence/ui/stage8/{baseline.json,baseline.md,before/*.png}. */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, assert, launchBrowser, openActorPage, relPath, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const EV = path.join(REPO_ROOT, ".artifacts/ui/stage8");
const BEFORE = path.join(EV, "before");
fs.mkdirSync(BEFORE, { recursive: true });
const sleep = (page, ms) => page.waitForTimeout(ms);
const webDigest = () => {
  const base = path.join(REPO_ROOT, "clients/web"); const files = [];
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name) || e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else files.push(f); } };
  walk(base); files.sort(); const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); h.update(path.relative(base, f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
};
const TOKENS = [
  ["task-id", /\btask-\d+\b/g], ["rev", /\brev\s*\d+\b/gi], ["run-id", /\brun-\d+\b/g], ["epoch", /\bepoch\s*\d+\b/gi],
  ["node-id", /\bnode\s*N\d+\b/gi], ["approval-id", /\bapproval-\d+\b/g], ["sha256", /\bsha256:[0-9a-f]{6,}/gi],
  ["raw PENDING", /\braw\s+PENDING\b/g], ["PENDING(enum)", /\bPENDING\b/g], ["truncated", /\btruncated\b/gi],
  ["schema", /\bschema\b/gi], ["executable", /\bexecutable\b/gi], ["boundDigest", /\bboundDigest\b|bound digest/gi],
  ["previewDigest", /\bpreviewDigest\b|preview digest/gi], ["baselineDigest", /\bbaselineDigest\b|baseline digest/gi],
  ["workspaceRev", /\bworkspaceRev\b/gi], ["A4 revalidate", /A4\s+revalidat/gi], ["SOP action code", /\bstop-new-writes\b/gi],
  ["API enum choice", /\b(?:CORRECT|ACCEPT|RETURN|REPLAN|REQUEST_REVISION|CANCEL)\b/g], ["Approval KIND enum", /Approval\s+(?:CORRECTION|FINAL)\b/g],
  ["SOP projection", /SOP projection/gi], ["advisory", /\badvisory\b/gi],
];
const COUNTDOWN_PATTERNS = [
  ["remaining-seconds", /\b\d+\s*s\s+remaining\b/g], ["expires-in", /\bExpires?\s+in\s+[^.;\n]{1,24}/g], ["expires-remaining", /\b\d+\s*(?:m|h)\s+\d+\s*s?\s*remaining\b/g],
  ["relative-min", /\b(?:expires?\s+)?in\s+\d+\s*m(?:\s+\d+\s*s)?/gi], ["zh-approx", /约\s*\d+\s*(?:分钟|小时|秒)后?过期/g], ["any-remaining", /\b\d+\s*(?:s|sec|seconds?)\s+remaining\b/g],
];
async function stableHeight(page) { let last = -1; const t0 = Date.now(); while (Date.now() - t0 < 3500) { const h = await page.evaluate(() => document.documentElement.scrollHeight); if (h === last) return h; last = h; await sleep(page, 220); } return last; }
async function shot(page, name, fullPage = true) { const f = path.join(BEFORE, `${name}.png`); await page.screenshot({ path: f, fullPage }); const buf = fs.readFileSync(f); return { file: relPath(f), sha256: crypto.createHash("sha256").update(buf).digest("hex"), bytes: buf.length, fullPage }; }
async function gotoApproval(page, key, opts = {}) {
  const t = state.tasks[key];
  await page.goto(urlFor(state, { project: "P9", task: t.taskId, approval: t.approvalId, lang: opts.lang || "en", theme: opts.theme || "light" }), { waitUntil: "domcontentloaded" });
  await waitWorkbenchReady(page); await openWorkbenchTab(page, "approvals"); await sleep(page, 900);
}
async function gotoOverview(page, key, opts = {}) {
  const t = state.tasks[key];
  await page.goto(urlFor(state, { project: "P9", task: t.taskId, lang: opts.lang || "en", theme: opts.theme || "light" }), { waitUntil: "domcontentloaded" });
  await waitWorkbenchReady(page); await sleep(page, 900);
}
async function auditDefault(page, label, { viewport, lang, theme, key }) {
  return page.evaluate(({ TRaw, CRaw, label, viewport, lang, theme, key }) => {
    const tokenDefs = JSON.parse(TRaw); const cdDefs = JSON.parse(CRaw);
    const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden && getComputedStyle(e).visibility !== "hidden");
    const bodyText = (document.body.innerText || "").replace(/\u00a0/g, " ");
    const text = bodyText;
    const tokens = {};
    for (const [name, src] of tokenDefs) { const re = new RegExp(src, "g"); const m = text.match(re) || []; if (m.length) tokens[name] = { count: m.length, samples: [...new Set(m)].slice(0, 6) }; }
    const countdowns = {};
    for (const [name, src] of cdDefs) { const re = new RegExp(src, "g"); const m = text.match(re) || []; if (m.length) countdowns[name] = { count: m.length, samples: [...new Set(m)].slice(0, 8) }; }
    const visibleButtons = [...document.querySelectorAll("button, [role='button'], a.ac-btn, a.ac-button")].filter(vis).map((b) => ({ id: b.id || "", text: (b.innerText || "").replace(/\s+/g, " ").trim().slice(0, 60), cls: String(b.className || "").slice(0, 70), primary: /primary/.test(String(b.className || "")), inHeader: Boolean(b.closest(".ac-topbar, .ac-workspace-head, header")), inPanel: Boolean(b.closest("#consoleTabPanel-approvals, #consoleTabPanel-overview")) }));
    const primaries = visibleButtons.filter((b) => b.primary);
    const chrome = {
      projectInputVisible: vis(document.querySelector("#consoleProject")), projectInputValue: document.querySelector("#consoleProject")?.value || null,
      legacyCardsLink: vis(document.querySelector("#consoleLegacyLink, #consoleLegacyCardsLink, [data-action='open-legacy-link']")),
      legacyConsoleText: /Legacy console|Legacy cards/i.test(document.querySelector(".ac-topbar")?.innerText || ""),
      advancedDeveloperText: /Advanced\s*\/\s*Developer|Advanced|Developer/i.test((document.querySelector(".ac-topbar, .ac-workspace-head")?.innerText || "")),
      needsPills: [...document.querySelectorAll("*")].filter((e) => vis(e) && e.children.length === 0 && /^Needs you:?\s*\d+/.test((e.innerText || "").trim())).length,
      needsText: (document.querySelector(".ac-topbar")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 260),
      newTaskButtonVisible: vis(document.querySelector("#consoleNewTask")),
      languageThemeButtons: [...document.querySelectorAll("button")].filter((b) => vis(b) && /^(EN|中文|Dark|Light|Theme|Language)/i.test((b.innerText || "").trim())).length,
      deepLinkNoteVisible: vis(document.querySelector("#consoleWorkspaceNote")), deepLinkNoteText: (document.querySelector("#consoleWorkspaceNote")?.innerText || "").trim().slice(0, 120),
      legacyShellVisible: vis(document.querySelector("#legacyShell")),
      dialogsVisible: [...document.querySelectorAll("[role='dialog'], [role='alertdialog']")].filter(vis).length,
      disclosuresVisible: [...document.querySelectorAll("details > summary, [data-wb-disclosure] > summary")].filter(vis).map((s) => (s.innerText || "").replace(/\s+/g, " ").trim().slice(0, 50)),
      detailsOpen: [...document.querySelectorAll("details[open]")].filter(vis).map((d) => (d.querySelector("summary")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 50)),
    };
    const firstViewport = { h: window.innerHeight, elements: [] };
    const panel = document.querySelector("#consoleTabPanel-approvals, #consoleTabPanel-overview");
    const heading = document.querySelector("#consoleApprovalDetailTitle, #consoleOverviewSummary, #consoleOverviewCurrent, #consoleTabHeading-approvals, #consoleTabHeading-overview");
    return {
      label, viewport, lang, theme, key, url: location.pathname + location.search,
      docHeight: document.documentElement.scrollHeight, scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth,
      visibleTextLength: text.length, visibleTextSample: text.replace(/\s+/g, " ").trim().slice(0, 1600),
      tokens, tokenTotal: Object.values(tokens).reduce((a, b) => a + b.count, 0),
      countdowns, countdownPatternCount: Object.keys(countdowns).length,
      advisoryCount: tokens.advisory?.count || 0,
      actions: { visibleButtons: visibleButtons.length, primaries: primaries.map((b) => ({ id: b.id, text: b.text, inPanel: b.inPanel })), panelButtons: visibleButtons.filter((b) => b.inPanel).map((b) => ({ id: b.id, text: b.text, primary: b.primary })) },
      chrome,
      disclosures: chrome.disclosuresVisible,
      headerText: (document.querySelector(".ac-workspace-head")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 300),
      panelText: (panel?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 1200),
      firstHeadingText: (heading?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 140),
    };
  }, { TRaw: JSON.stringify(TOKENS.map(([n, r]) => [n, r.source])), CRaw: JSON.stringify(COUNTDOWN_PATTERNS.map(([n, r]) => [n, r.source])), label, viewport, lang, theme, key });
}

const fixture = await startFixture({ extraArgs: ["--stage7"] });
const state = fixture.state;
const { browser } = await launchBrowser();
const webBefore = webDigest();
const out = { schemaVersion: "1", stage: "Stage 8 baseline (before default-view redesign)", task: "task-175", generatedAt: new Date().toISOString(), web: webBefore, fixture: { flag: "--stage7", tasks: 241 }, measurements: {}, screenshots: [], notes: [] };
try {
  // ---- 1440 light/en: Approvals default + expanded, Overview A1/HOLDING, empty, queue, history, confirm ----
  {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await gotoApproval(page, "reviewA1");
      out.measurements.approvalsDefaultA1 = await auditDefault(page, "approvals-default-reviewA1", { viewport: "1440x900", lang: "en", theme: "light", key: "reviewA1" });
      out.screenshots.push({ name: "approvals-default-1440x900-light-en", ...(await shot(page, "approvals-default-1440x900-light-en")) });
      // expanded preview (Review changes baseline)
      await page.locator("#consoleApprovalPreviewSummary").click(); await sleep(page, 900);
      out.measurements.approvalsA1PreviewExpandedHeight = await stableHeight(page);
      out.measurements.approvalsExpandedA1 = await auditDefault(page, "approvals-expanded-reviewA1", { viewport: "1440x900", lang: "en", theme: "light", key: "reviewA1" });
      out.screenshots.push({ name: "approvals-expanded-review-changes-1440x900-light-en", ...(await shot(page, "approvals-expanded-review-changes-1440x900-light-en")) });
      // Overview reviewA1
      await gotoOverview(page, "reviewA1");
      out.measurements.overviewA1 = await auditDefault(page, "overview-reviewA1", { viewport: "1440x900", lang: "en", theme: "light", key: "reviewA1" });
      out.screenshots.push({ name: "overview-reviewA1-1440x900-light-en", ...(await shot(page, "overview-reviewA1-1440x900-light-en")) });
      // richReview default (2 pending queue)
      await gotoApproval(page, "richReview");
      out.measurements.approvalsDefaultRichReview = await auditDefault(page, "approvals-default-richReview-2pending", { viewport: "1440x900", lang: "en", theme: "light", key: "richReview" });
      out.screenshots.push({ name: "approvals-default-queue-2pending-1440x900-light-en", ...(await shot(page, "approvals-default-queue-2pending-1440x900-light-en")) });
      // history (decided with reason)
      await gotoApproval(page, "reasonDecided");
      out.measurements.approvalsDecidedHistory = await auditDefault(page, "approvals-decided-reasonDecided", { viewport: "1440x900", lang: "en", theme: "light", key: "reasonDecided" });
      out.screenshots.push({ name: "history-decided-reason-1440x900-light-en", ...(await shot(page, "history-decided-reason-1440x900-light-en")) });
      // veto confirm baseline
      await gotoApproval(page, "reviewA1");
      await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="CANCEL"]').click(); await sleep(page, 750);
      const confirm = await page.evaluate(() => { const q = (s) => document.querySelector(s); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim(); return { dialog: Boolean(q("#consoleConfirmDialog")), kind: q("#consoleConfirmSubmit")?.getAttribute("data-confirm-kind"), text: t(q("#consoleConfirmDialog")).slice(0, 900), fields: [...document.querySelectorAll("#consoleConfirmDialog input, #consoleConfirmDialog textarea, #consoleConfirmDialog select")].map((e) => e.id) }; });
      out.measurements.vetoConfirm = confirm;
      out.screenshots.push({ name: "confirm-veto-1440x900-light-en", ...(await shot(page, "confirm-veto-1440x900-light-en")) });
      await page.keyboard.press("Escape"); await sleep(page, 350);
    } finally { await context.close(); }
  }
  // ---- 1024 light/en: Approvals default ----
  {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1024, height: 768 }, lang: "en", theme: "light" });
    try {
      await gotoApproval(page, "reviewA1");
      out.measurements.approvalsDefault1024 = await auditDefault(page, "approvals-default-1024", { viewport: "1024x768", lang: "en", theme: "light", key: "reviewA1" });
      out.screenshots.push({ name: "approvals-default-1024x768-light-en", ...(await shot(page, "approvals-default-1024x768-light-en")) });
    } finally { await context.close(); }
  }
  // ---- 390 dark/zh: Approvals default + expanded (mobile F7/side-by-side baseline), Overview ----
  {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" });
    try {
      await gotoApproval(page, "reviewA1", { lang: "zh", theme: "dark" });
      out.measurements.approvalsDefault390ZhDark = await auditDefault(page, "approvals-default-390-zh-dark", { viewport: "390x844", lang: "zh", theme: "dark", key: "reviewA1" });
      out.screenshots.push({ name: "approvals-default-390x844-dark-zh", ...(await shot(page, "approvals-default-390x844-dark-zh")) });
      await page.locator("#consoleApprovalPreviewSummary").click(); await sleep(page, 900);
      out.measurements.approvalsExpanded390ZhDarkHeight = await stableHeight(page);
      out.measurements.mobilePreview = await page.evaluate(() => {
        const vis = (e) => Boolean(e && e.getClientRects().length > 0 && !e.hidden);
        const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
        const ids = ["consoleDiffPrevChange", "consoleDiffNextChange", "consoleDiffModeUnified", "consoleDiffModeSplit", "consoleDiffNarrowHint", "consoleDiffF7Hint", "consoleReviewDiffToolbar"];
        const out = {};
        for (const id of ids) { const e = document.getElementById(id); out[id] = { exists: Boolean(e), visible: vis(e), text: t(e).slice(0, 80) }; }
        out.f7HintText = [...document.querySelectorAll("*")].filter((e) => vis(e) && /F7|Shift\+F7/.test(e.innerText || "") && e.children.length === 0).map((e) => t(e).slice(0, 80)).slice(0, 6);
        out.splitVisible = vis(document.getElementById("consoleDiffModeSplit"));
        out.toolbarButtonCount = document.querySelectorAll("#consoleReviewDiffToolbar button").length;
        out.narrowForced = document.querySelector("#consoleReviewDiff")?.getAttribute("data-narrow-forced");
        return out;
      });
      out.screenshots.push({ name: "approvals-expanded-mobile-390x844-dark-zh", ...(await shot(page, "approvals-expanded-mobile-390x844-dark-zh")) });
      await gotoOverview(page, "reviewA1", { lang: "zh", theme: "dark" });
      out.measurements.overview390ZhDark = await auditDefault(page, "overview-390-zh-dark", { viewport: "390x844", lang: "zh", theme: "dark", key: "reviewA1" });
      out.screenshots.push({ name: "overview-reviewA1-390x844-dark-zh", ...(await shot(page, "overview-reviewA1-390x844-dark-zh")) });
    } finally { await context.close(); }
  }
  // ---- 320 light/en: Approvals default ----
  {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 320, height: 700 }, lang: "en", theme: "light" });
    try {
      await gotoApproval(page, "reviewA1");
      out.measurements.approvalsDefault320 = await auditDefault(page, "approvals-default-320", { viewport: "320x700", lang: "en", theme: "light", key: "reviewA1" });
      out.screenshots.push({ name: "approvals-default-320x700-light-en", ...(await shot(page, "approvals-default-320x700-light-en")) });
    } finally { await context.close(); }
  }
  // ---- HOLDING overview (alice) + empty approvals (s4Run01) + richFinal (A2 FINAL default) ----
  {
    const { context, page } = await openActorPage(browser, state, "alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await gotoOverview(page, "p3Holding");
      out.measurements.overviewHolding = await auditDefault(page, "overview-holding", { viewport: "1440x900", lang: "en", theme: "light", key: "p3Holding" });
      out.screenshots.push({ name: "overview-holding-1440x900-light-en", ...(await shot(page, "overview-holding-1440x900-light-en")) });
    } finally { await context.close(); }
  }
  {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await gotoApproval(page, "s4Run01");
      out.measurements.approvalsEmpty = await auditDefault(page, "approvals-empty", { viewport: "1440x900", lang: "en", theme: "light", key: "s4Run01" });
      out.screenshots.push({ name: "approvals-empty-1440x900-light-en", ...(await shot(page, "approvals-empty-1440x900-light-en")) });
      await gotoApproval(page, "richFinal");
      out.measurements.approvalsDefaultRichFinal = await auditDefault(page, "approvals-default-richFinal-A2", { viewport: "1440x900", lang: "en", theme: "light", key: "richFinal" });
      out.screenshots.push({ name: "approvals-default-richFinal-1440x900-light-en", ...(await shot(page, "approvals-default-richFinal-1440x900-light-en")) });
      await gotoOverview(page, "s4Run01");
      out.measurements.overviewEmpty = await auditDefault(page, "overview-empty-s4Run01", { viewport: "1440x900", lang: "en", theme: "light", key: "s4Run01" });
    } finally { await context.close(); }
  }
  out.webAfter = webDigest();
  out.notes.push("Baseline captured before any Stage 8 default-view redesign edits; web digest before/after this run must match (f726361f…).");
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}
fs.writeFileSync(path.join(EV, "baseline.json"), JSON.stringify(out, null, 2) + "\n");
// ---- baseline.md ----
const m = out.measurements;
const row = (label, x) => `| ${label} | ${x} |`;
const tokenRows = Object.entries(m.approvalsDefaultA1.tokens).map(([k, v]) => `| \`${k}\` | ${v.count} | ${v.samples.map((s) => "`" + s + "`").join(", ")} |`).join("\n");
const cdRows = Object.entries(m.approvalsDefaultA1.countdowns).map(([k, v]) => `| \`${k}\` | ${v.count} | ${v.samples.map((s) => "`" + s + "`").join(", ")} |`).join("\n");
const L = [
  "# Stage 8 baseline — default approver view BEFORE redesign (task-175)",
  "",
  `Captured on frozen pre-Stage-8 web **\`${out.webBefore.digest}\`** (${out.webBefore.files} files, ${out.webBefore.bytes} B) with fixture \`--stage7\`; no app edits; before-screenshots in \`before/\` (${out.screenshots.length} PNGs).`,
  "",
  "## 1. Heights (1440×900 light/en unless noted)",
  "",
  "| View | Height (px) | Target (Stage 8) |",
  "| --- | ---: | --- |",
  row("Approvals default collapsed — reviewA1 (1 pending)", `${m.approvalsDefaultA1.docHeight} → **≤ 800** (baseline 1487)`),
  row("Approvals preview expanded (Review changes) — reviewA1", `${m.approvalsA1PreviewExpandedHeight} (not gated; expert mode)`),
  row("Approvals default — richReview (2 pending queue)", `${m.approvalsDefaultRichReview.docHeight}`),
  row("Approvals default — richFinal (A2 FINAL)", `${m.approvalsDefaultRichFinal.docHeight}`),
  row("Approvals empty — s4Run01", `${m.approvalsEmpty.docHeight} → ≤ 600`),
  row("Overview reviewA1", `${m.overviewA1.docHeight} → **≤ 700**`),
  row("Overview HOLDING (p3Holding)", `${m.overviewHolding.docHeight} → ≤ 700`),
  row("Overview empty (s4Run01)", `${m.overviewEmpty.docHeight}`),
  row("Approvals 1024×768 default — reviewA1", `${m.approvalsDefault1024.docHeight}`),
  row("Approvals 390×844 dark/zh default — reviewA1", `${m.approvalsDefault390ZhDark.docHeight}`),
  row("Approvals 390×844 dark/zh preview expanded", `${m.approvalsExpanded390ZhDarkHeight}`),
  row("Approvals 320×700 light/en default — reviewA1", `${m.approvalsDefault320.docHeight}`),
  row("Overview 390×844 dark/zh — reviewA1", `${m.overview390ZhDark.docHeight}`),
  "",
  "## 2. Default visible technical tokens (Approvals default reviewA1, 1440 light/en; visible innerText only, closed details excluded)",
  "",
  `Total matched technical-token occurrences: **${m.approvalsDefaultA1.tokenTotal}** across ${Object.keys(m.approvalsDefaultA1.tokens).length} token classes (target after Stage 8: **0** for §4.4 classes; default layer).`,
  "",
  "| Token class | Count | Examples |",
  "| --- | ---: | --- |",
  tokenRows || "| (none) | 0 | |",
  "",
  "Token counts on other default views:",
  ...["overviewA1", "approvalsDefaultRichReview", "approvalsDefaultRichFinal", "approvalsEmpty", "overviewHolding", "overviewEmpty", "approvalsDefault390ZhDark", "overview390ZhDark"].map((k) => `- ${k}: **${m[k].tokenTotal}** tokens (${Object.entries(m[k].tokens || {}).map(([t, v]) => `${t}×${v.count}`).join(", ") || "none"})`),
  "",
  "## 3. Advisories, countdowns, actions",
  "",
  `- Advisory occurrences in default Approvals (reviewA1, 1440): **${m.approvalsDefaultA1.advisoryCount}**; Overview: **${m.overviewA1.advisoryCount}**; richReview: **${m.approvalsDefaultRichReview.advisoryCount}**; target after Stage 8: ≤1 per view.`,
  `- Countdown formats in default Approvals: ${Object.keys(m.approvalsDefaultA1.countdowns).length} patterns (distinct patterns ${Object.keys(m.approvalsDefaultA1.countdowns).join(", ") || "none"}); target: 1 consistent human format.`,
  "",
  "| Countdown pattern | Count | Samples |",
  "| --- | ---: | --- |",
  cdRows || "| (none) | 0 | |",
  "",
  `- Primary actions default Approvals (1440): **${m.approvalsDefaultA1.actions.primaries.length}** — ${JSON.stringify(m.approvalsDefaultA1.actions.primaries)}; panel buttons ${m.approvalsDefaultA1.actions.panelButtons.length}: ${JSON.stringify(m.approvalsDefaultA1.actions.panelButtons.map((b) => b.text))}.`,
  `- Primary actions default Overview (1440): **${m.overviewA1.actions.primaries.length}** — ${JSON.stringify(m.overviewA1.actions.primaries)}; panel buttons ${m.overviewA1.actions.panelButtons.length}: ${JSON.stringify(m.overviewA1.actions.panelButtons.map((b) => b.text))}.`,
  `- Default first heading: Approvals \`${m.approvalsDefaultA1.firstHeadingText}\`; Overview \`${m.overviewA1.firstHeadingText}\`; richReview \`${m.approvalsDefaultRichReview.firstHeadingText}\`; richFinal \`${m.approvalsDefaultRichFinal.firstHeadingText}\`.`,
  "",
  "## 4. Chrome / legacy / dev / project / needs / deep-link",
  "",
  `- Approvals default 1440: project input visible **${m.approvalsDefaultA1.chrome.projectInputVisible}** (value \`${m.approvalsDefaultA1.chrome.projectInputValue}\`); legacy link visible **${m.approvalsDefaultA1.chrome.legacyCardsLink}**; "Legacy console/cards" in topbar **${m.approvalsDefaultA1.chrome.legacyConsoleText}**; Advanced/Developer text in header/topbar **${m.approvalsDefaultA1.chrome.advancedDeveloperText}**; needs-count pills **${m.approvalsDefaultA1.chrome.needsPills}**; language/theme buttons **${m.approvalsDefaultA1.chrome.languageThemeButtons}**; New task button visible **${m.approvalsDefaultA1.chrome.newTaskButtonVisible}**; deep-link note visible **${m.approvalsDefaultA1.chrome.deepLinkNoteVisible}** (\`${m.approvalsDefaultA1.chrome.deepLinkNoteText}\`); legacy shell visible **${m.approvalsDefaultA1.chrome.legacyShellVisible}**.`,
  `- Topbar text (Approvals default): \`${m.approvalsDefaultA1.chrome.needsText || m.approvalsDefaultA1.headerText}\`.`,
  `- Overview 1440: project input visible **${m.overviewA1.chrome.projectInputVisible}**; legacy link **${m.overviewA1.chrome.legacyCardsLink}**; advanced/developer text **${m.overviewA1.chrome.advancedDeveloperText}**; needs pills **${m.overviewA1.chrome.needsPills}**; deep-link note **${m.overviewA1.chrome.deepLinkNoteVisible}**.`,
  `- 390 dark/zh Approvals default: needs pills **${m.approvalsDefault390ZhDark.chrome.needsPills}**; project input **${m.approvalsDefault390ZhDark.chrome.projectInputVisible}**; deep-link note **${m.approvalsDefault390ZhDark.chrome.deepLinkNoteVisible}**.`,
  `- Default visible disclosures: Approvals \`${JSON.stringify(m.approvalsDefaultA1.disclosures)}\`; Overview \`${JSON.stringify(m.overviewA1.disclosures)}\`; open details: \`${JSON.stringify(m.approvalsDefaultA1.chrome.detailsOpen)}\`.`,
  "",
  "## 5. Mobile F7 / side-by-side baseline (390×844 dark/zh, preview expanded)",
  "",
  `- Toolbar buttons in DOM: ${m.mobilePreview.toolbarButtonCount}; split visible: **${m.mobilePreview.splitVisible}**; narrowForced: \`${m.mobilePreview.narrowForced}\`.`,
  `- Visible F7/Shift+F7 hint text: ${JSON.stringify(m.mobilePreview.f7HintText)}; F7 buttons: Prev visible **${m.mobilePreview.consoleDiffPrevChange?.visible}**, Next visible **${m.mobilePreview.consoleDiffNextChange?.visible}**; Split visible **${m.mobilePreview.consoleDiffModeSplit?.visible}**; narrow hint visible **${m.mobilePreview.consoleDiffNarrowHint?.visible}**.`,
  "",
  "## 6. Veto confirm baseline (reviewA1 CANCEL, 1440 light/en)",
  "",
  `- Dialog: ${m.vetoConfirm.dialog}; submit kind: \`${m.vetoConfirm.kind}\`; fields: ${JSON.stringify(m.vetoConfirm.fields)}.`,
  `- Text: \`${m.vetoConfirm.text.slice(0, 500)}\``,
  "",
  "## 7. Before screenshots (`before/`)",
  "",
  ...out.screenshots.map((s) => `- \`${s.name}.png\` — ${s.bytes} B, sha256 \`${s.sha256.slice(0, 16)}…\`${s.fullPage ? "" : " (viewport)"}`),
  "",
  "## 8. Measured facts to compare after Stage 8",
  "",
  "- Approvals default height: **1487 px** (target ≤800); Overview reviewA1 **937 px** (target ≤700), HOLDING **929 px** (target ≤700), empty **900 px** (target ≤600); Approvals expanded (Review changes) 2798 px not height-gated.",
  `- Default technical tokens: **${m.approvalsDefaultA1.tokenTotal}** on Approvals reviewA1 (target 0); advisories **${m.approvalsDefaultA1.advisoryCount}** (target ≤1); countdown patterns **${Object.keys(m.approvalsDefaultA1.countdowns).length}** (target 1); primaries **${m.approvalsDefaultA1.actions.primaries.length}** (target 1); legacy/dev/project chrome present as listed above (target 0).`,
  "- Mobile preview renders F7 buttons/hint and side-by-side option at 390 (target: not rendered); 7A/7B capabilities must remain reachable via the Stage 8 Review changes entry.",
  "",
  `Captured ${out.generatedAt}; web before/after run: \`${out.webBefore.digest}\` / \`${out.webAfter.digest}\` (${out.webBefore.digest === out.webAfter.digest ? "unchanged" : "CHANGED"}).`,
];
fs.writeFileSync(path.join(EV, "baseline.md"), L.join("\n") + "\n");
console.log("baseline captured:", JSON.stringify({ web: out.webBefore, screenshots: out.screenshots.length, a1: m.approvalsDefaultA1.docHeight, a1Expanded: m.approvalsA1PreviewExpandedHeight, overview: m.overviewA1.docHeight, holding: m.overviewHolding.docHeight, empty: m.approvalsEmpty.docHeight, tokens: m.approvalsDefaultA1.tokenTotal, advisory: m.approvalsDefaultA1.advisoryCount, primaries: m.approvalsDefaultA1.actions.primaries.length }));
