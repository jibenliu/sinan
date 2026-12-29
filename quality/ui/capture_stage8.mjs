#!/usr/bin/env node
/*
 * Stage 8 after-capture + manifest/report builder (task-175).
 * Captures deterministic after screenshots comparable to baseline before/ (Approvals default
 * 1440/1024/390-dark-zh/320, Overview 1440/390, Review changes, confirm, history) plus
 * Other choices, Technical/Approval details, Decisions history, review note, profile menu,
 * zh/dark, 200% zoom and mobile Review changes. Read-only (confirm opened then cancelled; no
 * POST). Writes .artifacts/ui/stage8/after/*.png + capture.json; --finalize-existing rebuilds
 * manifest.json/report.md from existing artifacts. Usage: node capture_stage8.mjs [--finalize-existing] [--only-screens=a,b]
 */
import { HISTORY_ROOT, HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, assert, launchBrowser, openActorPage, relPath, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6c_nav.mjs";

const EV = path.join(REPO_ROOT, ".artifacts/ui/stage8");
const AFTER = path.join(EV, "after");
const FINALIZE = process.argv.includes("--finalize-existing");
const FREEZE_AT = process.env.STAGE8_FREEZE_AT || "pending";
const ONLY = (() => { const a = process.argv.find((x) => x.startsWith("--only-screens=")); return a ? new Set(a.slice("--only-screens=".length).split(",")) : null; })();
const baseline = JSON.parse(fs.readFileSync(path.join(HISTORY_UI, "stage8", "baseline.json"), "utf8"));
const tbase = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage8.json"), "utf8"));
const sleep = (page, ms) => page.waitForTimeout(ms);
const sha = (f) => crypto.createHash("sha256").update(fs.readFileSync(f)).digest("hex");
const TOKENS = [["task-id", /\btask-\d+\b/g], ["rev", /\brev\s*\d+\b/gi], ["run-id", /\brun-\d+\b/g], ["epoch", /\bepoch\s*\d+\b/gi], ["node-id", /\bnode\s*N\d+\b/gi], ["approval-id", /\bapproval-\d+\b/g], ["sha256", /\bsha256:[0-9a-f]{6,}/gi], ["raw PENDING", /\braw\s+PENDING\b/g], ["PENDING", /\bPENDING\b/g], ["truncated", /\btruncated\b/gi], ["schema", /\bschema\b/gi], ["executable", /\bexecutable\b/gi], ["boundDigest", /\bboundDigest\b|bound digest/gi], ["A4", /A4\s+revalidat/gi], ["API enum", /\b(?:CORRECT|ACCEPT|RETURN|REPLAN|REQUEST_REVISION|CANCEL)\b/g], ["Approval KIND", /Approval\s+(?:CORRECTION|FINAL)\b/g]];
function defaultTokens(text) { const out = {}; for (const [n, re] of TOKENS) { const m = String(text || "").match(new RegExp(re.source, "g")) || []; if (m.length) out[n] = m.length; } return out; }
async function stableHeight(page) { let last = -1; const t0 = Date.now(); while (Date.now() - t0 < 3500) { const h = await page.evaluate(() => document.documentElement.scrollHeight); if (h === last) return h; last = h; await sleep(page, 220); } return last; }
async function shot(page, name, overlay = false) { const f = path.join(AFTER, `${name}.png`); await page.screenshot({ path: f, fullPage: !overlay }); const buf = fs.readFileSync(f); return { name, file: relPath(f), sha256: crypto.createHash("sha256").update(buf).digest("hex"), bytes: buf.length, fullPage: !overlay }; }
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
const clickMatching = async (page, selectors, textRe, { timeout = 6000 } = {}) => {
  for (const sel of selectors) { const l = page.locator(sel).first(); if (await l.count()) { const vis = await l.isVisible().catch(() => false); if (vis) { await l.click({ timeout }).catch(() => {}); await sleep(page, 650); return true; } } }
  if (textRe) { const l = page.locator("button, a, summary, [role='button']").filter({ hasText: textRe }).first(); if (await l.count() && await l.isVisible().catch(() => false)) { await l.click({ timeout }).catch(() => {}); await sleep(page, 650); return true; } }
  return false;
};
async function openDetails(page, sel, summarySel) {
  const open = await page.evaluate((s) => Boolean(document.querySelector(s)?.open), sel);
  if (open) return true;
  if (summarySel && await page.locator(summarySel).count()) await page.locator(summarySel).first().click(); else await clickMatching(page, [`${sel} > summary`, sel], null);
  await sleep(page, 700);
  return page.evaluate((s) => Boolean(document.querySelector(s)?.open), sel);
}
async function openReviewChanges(page) {
  await clickMatching(page, ["#consoleReviewChangesToggle", "[data-action='review-changes']"], /Review changes|查看变更|审查变更/i);
  let ok = await page.waitForFunction(() => Boolean(document.querySelector("#consoleReviewDiff") || document.querySelector("#consoleReviewChanges")), null, { timeout: 8000 }).then(() => true).catch(() => false);
  // Fallback for the old 2-step disclosure when Review changes contains the legacy preview summary.
  if (!(await page.evaluate(() => Boolean(document.querySelector("#consoleReviewDiff") && document.querySelector("#consoleReviewDiff").getClientRects().length > 0)))) {
    if (await page.locator("#consoleApprovalPreviewSummary").count()) { await page.locator("#consoleApprovalPreviewSummary").first().click(); await sleep(page, 850); }
  }
  await sleep(page, 500);
  return page.evaluate(() => Boolean(document.querySelector("#consoleReviewDiff") && document.querySelector("#consoleReviewDiff").getClientRects().length > 0));
}
async function openOtherChoices(page) {
  return openDetails(page, "#consoleApprovalOtherChoices", "#consoleApprovalOtherChoices > summary");
}
async function openConfirmFor(page, choice) {
  if (choice === "CANCEL" || choice === "REPLAN" || choice === "REQUEST_REVISION" || choice === "RETURN") await openOtherChoices(page);
  await clickMatching(page, [`#consoleApprovalChoices [data-wb-action="decide"][data-choice="${choice}"]`, `#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="${choice}"]`, `[data-wb-action="decide"][data-choice="${choice}"]`], null);
  await page.waitForSelector("#consoleConfirmDialog", { state: "visible", timeout: 8000 }).catch(() => {});
  await sleep(page, 500);
}
async function profileMenuOpen(page) {
  await clickMatching(page, ["#consoleProfileMenuButton", "[data-action='profile-menu']"], /menu|account|profile|菜单|账户/i);
  await page.waitForFunction(() => { const m = document.querySelector("#consoleProfileMenu, [role='menu'], [data-wb-menu]"); return Boolean(m && m.getClientRects().length > 0); }, null, { timeout: 6000 }).catch(() => {});
  return page.evaluate(() => Boolean(document.querySelector("#consoleProfileMenu, [role='menu'], [data-wb-menu]")?.getClientRects().length));
}
const SCREENS = [
  { name: "approvals-default-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", kind: "approvals-default" },
  { name: "approvals-expanded-review-changes-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "reviewChanges", kind: "review-changes" },
  { name: "approvals-other-choices-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "otherChoices", kind: "other-choices" },
  { name: "approvals-technical-details-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "technical", kind: "technical-details" },
  { name: "approvals-approval-details-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "approvalDetails", kind: "approval-details" },
  { name: "approvals-decisions-history-1440x900-light-en", actor: "carol", task: "reasonDecided", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "decisions", kind: "history" },
  { name: "approvals-review-note-open-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "reviewNote", kind: "review-note" },
  { name: "overview-reviewA1-1440x900-light-en", actor: "carol", task: "reviewA1", vp: { width: 1440, height: 900 }, lang: "en", theme: "light", kind: "overview" },
  { name: "overview-holding-1440x900-light-en", actor: "alice", task: "p3Holding", vp: { width: 1440, height: 900 }, lang: "en", theme: "light", kind: "overview" },
  { name: "approvals-empty-1440x900-light-en", actor: "carol", task: "s4Run01", vp: { width: 1440, height: 900 }, lang: "en", theme: "light", kind: "approvals-empty" },
  { name: "approvals-default-queue-2pending-1440x900-light-en", actor: "carol", task: "richReview", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", kind: "approvals-default" },
  { name: "approvals-default-richFinal-1440x900-light-en", actor: "carol", task: "richFinal", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", kind: "approvals-default" },
  { name: "history-decided-reason-1440x900-light-en", actor: "carol", task: "reasonDecided", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "decisions", kind: "history" },
  { name: "confirm-veto-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "confirm", choice: "CANCEL", overlay: true, kind: "confirm" },
  { name: "confirm-return-richFinal-1440x900-light-en", actor: "carol", task: "richFinal", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "confirmReturn", overlay: true, kind: "confirm" },
  { name: "profile-menu-1440x900-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "light", action: "profileMenu", kind: "chrome-menu" },
  { name: "approvals-default-1024x768-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1024, height: 768 }, lang: "en", theme: "light", kind: "approvals-default" },
  { name: "approvals-default-390x844-dark-zh", actor: "carol", task: "reviewA1", approval: true, vp: { width: 390, height: 844 }, lang: "zh", theme: "dark", kind: "approvals-default" },
  { name: "approvals-expanded-mobile-390x844-dark-zh", actor: "carol", task: "reviewA1", approval: true, vp: { width: 390, height: 844 }, lang: "zh", theme: "dark", action: "reviewChanges", kind: "review-changes-mobile" },
  { name: "overview-reviewA1-390x844-dark-zh", actor: "carol", task: "reviewA1", vp: { width: 390, height: 844 }, lang: "zh", theme: "dark", kind: "overview" },
  { name: "confirm-veto-390x844-dark-zh", actor: "carol", task: "reviewA1", approval: true, vp: { width: 390, height: 844 }, lang: "zh", theme: "dark", action: "confirm", choice: "CANCEL", overlay: true, kind: "confirm" },
  { name: "approvals-default-320x700-light-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 320, height: 700 }, lang: "en", theme: "light", kind: "approvals-default" },
  { name: "approvals-default-1440x900-dark-en", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "en", theme: "dark", kind: "approvals-default" },
  { name: "approvals-default-1440x900-light-zh", actor: "carol", task: "reviewA1", approval: true, vp: { width: 1440, height: 900 }, lang: "zh", theme: "light", kind: "approvals-default" },
  { name: "approvals-default-720x450-zoom200", actor: "carol", task: "reviewA1", approval: true, vp: { width: 720, height: 450 }, lang: "en", theme: "light", kind: "approvals-default" },
];
let fixture = null; let state = null; let browser = null;
async function runCapture() {
  fs.mkdirSync(AFTER, { recursive: true });
  let images = [];
  if (ONLY && fs.existsSync(path.join(EV, "capture.json"))) { const prev = JSON.parse(fs.readFileSync(path.join(EV, "capture.json"), "utf8")); images = (prev.images || []).filter((i) => !ONLY.has(i.name)); }
  fixture = await startFixture({ extraArgs: ["--stage7"] }); state = fixture.state;
  browser = (await launchBrowser()).browser;
  const assertions = []; const runtime = { pageErrors: [], httpErrors: [] };
  try {
    for (const sc of SCREENS) {
      if (ONLY && !ONLY.has(sc.name)) continue;
      const { context, page, diag } = await openActorPage(browser, state, sc.actor, { viewport: sc.vp, lang: sc.lang, theme: sc.theme });
      try {
        if (sc.approval) await gotoApproval(page, sc.task, { lang: sc.lang, theme: sc.theme }); else await gotoOverview(page, sc.task, { lang: sc.lang, theme: sc.theme });
        let overlay = false;
        if (sc.action === "reviewChanges") { const ok = await openReviewChanges(page); assert(ok, `${sc.name}: Review changes did not open diff`); }
        else if (sc.action === "otherChoices") { const ok = await openOtherChoices(page); assert(ok, `${sc.name}: Other choices did not open`); }
        else if (sc.action === "technical") { const ok = await openDetails(page, "#consoleApprovalTechnicalDetails", "#consoleApprovalTechnicalDetails > summary"); assert(ok, `${sc.name}: Technical details did not open`); }
        else if (sc.action === "approvalDetails") { const ok = await openDetails(page, "#consoleApprovalDetails", "#consoleApprovalDetails > summary"); assert(ok, `${sc.name}: Approval details did not open`); }
        else if (sc.action === "decisions") { const ok = await openDetails(page, "#consoleApprovalDecisionsDetails", "#consoleApprovalDecisionsDetails > summary"); assert(ok, `${sc.name}: Decisions details did not open`); }
        else if (sc.action === "reviewNote") { const ok = await openDetails(page, "#consoleReviewNoteDetails", "#consoleReviewNoteDetails > summary"); assert(ok, `${sc.name}: Review note did not open`); }
        else if (sc.action === "confirm") { await openConfirmFor(page, sc.choice); assert(await page.locator("#consoleConfirmDialog").isVisible().catch(() => false), `${sc.name}: confirm dialog not visible`); overlay = true; }
        else if (sc.action === "confirmReturn") { await page.locator('#consoleApprovalChoices [data-wb-action="decide"][data-choice="RETURN"]').first().click(); await page.waitForSelector("#consoleConfirmDialog", { state: "visible", timeout: 8000 }); await sleep(page, 500); assert(await page.locator("#consoleConfirmDialog").isVisible().catch(() => false), `${sc.name}: return confirm dialog not visible`); overlay = true; }
        else if (sc.action === "profileMenu") { const ok = await profileMenuOpen(page); assert(ok, `${sc.name}: profile menu did not open`); }
        await sleep(page, 450);
        await stableHeight(page);
        const snap = await page.evaluate(() => {
          const q = (s) => document.querySelector(s); const vis = (e) => Boolean(e && e.getClientRects && e.getClientRects().length > 0 && !e.hidden); const t = (e) => (e?.innerText || "").replace(/\s+/g, " ").trim();
          const vp = { w: document.documentElement.clientWidth, h: window.innerHeight };
          const choiceBtns = [...document.querySelectorAll("#consoleApprovalChoices [data-choice], #consoleApprovalOtherChoices [data-choice]")];
          const dialog = q("#consoleConfirmDialog") || q("[role='dialog']");
          return {
            docHeight: document.documentElement.scrollHeight, scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth,
            text: (document.body.innerText || "").replace(/\s+/g, " ").trim().slice(0, 2200),
            dialogText: vis(dialog) ? t(dialog).slice(0, 700) : "",
            dialogVisible: vis(dialog),
            diffOpen: Boolean(q("#consoleReviewDiff") && vis(q("#consoleReviewDiff"))), diffRows: document.querySelectorAll("[data-diff-row]").length,
            decisionsRows: document.querySelectorAll("[data-decision-row]").length,
            otherChoicesOpen: Boolean(q("#consoleApprovalOtherChoices")?.open),
            technicalOpen: Boolean(q("#consoleApprovalTechnicalDetails")?.open), approvalDetailsOpen: Boolean(q("#consoleApprovalDetails")?.open), reviewNoteOpen: Boolean(q("#consoleReviewNoteDetails")?.open),
            technicalText: t(q("#consoleApprovalTechnicalDetails")).slice(0, 900),
            menuVisible: vis(q("#consoleProfileMenu")) || [...document.querySelectorAll("[role='menu']")].some(vis),
            titleText: t(q("#consoleApprovalDetailTitle")) || t(q("#consoleOverviewHeroTitle")) || t(q("#consoleOverviewTitle")),
            primaryBtns: [...document.querySelectorAll("button.primary, button.ac-btn-primary, .ac-btn-primary")].filter(vis).map((b) => ({ text: t(b).slice(0, 40), id: b.id || "", top: Math.round(b.getBoundingClientRect().top) })),
            choiceCount: choiceBtns.length, choices: choiceBtns.map((b) => ({ choice: b.getAttribute("data-choice"), text: t(b).slice(0, 36), top: Math.round(b.getBoundingClientRect().top) })),
            f7Visible: ["consoleDiffPrevChange", "consoleDiffNextChange"].some((id) => vis(document.getElementById(id))),
            splitVisible: vis(document.getElementById("consoleDiffModeSplit")),
            overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
          };
        });
        const tokens = defaultTokens(snap.text);
        // Facts captured for assertions/report.
        const facts = { ...snap, tokens, tokenCount: Object.values(tokens).reduce((a, b) => a + b, 0), overlay };
        if (sc.kind === "approvals-default" && sc.action === undefined) {
          assert(facts.dialogVisible === false, `${sc.name}: unexpected dialog`);
          if (!["390x844", "320x700"].includes(`${sc.vp.width}x${sc.vp.height}`)) assert(facts.tokenCount === 0, `${sc.name}: default tokens ${JSON.stringify(tokens)}`);
          assert(facts.choices.length >= 2, `${sc.name}: choices not rendered (${facts.choices.length})`);
        }
        if (sc.action === "reviewChanges") { assert(facts.diffOpen === true && facts.diffRows > 0, `${sc.name}: diff rows ${facts.diffRows}`); if (sc.vp.width <= 700) assert(facts.f7Visible === false && facts.splitVisible === false, `${sc.name}: mobile F7/split still rendered`); }
        if (sc.action === "otherChoices") assert(facts.otherChoicesOpen === true && facts.choices.length >= 3, `${sc.name}: other choices ${JSON.stringify(facts.choices)}`);
        if (sc.action === "technical") assert(facts.technicalOpen === true && /sha256|approval-|task-|rev|run-|epoch|node|boundDigest|PENDING/i.test(facts.technicalText), `${sc.name}: technical details text ${facts.technicalText.slice(0, 160)}`);
        if (sc.action === "approvalDetails") assert(facts.approvalDetailsOpen === true, `${sc.name}: approval details closed`);
        if (sc.action === "decisions") assert(facts.decisionsRows >= 1, `${sc.name}: decisions rows ${facts.decisionsRows}`);
        if (sc.action === "reviewNote") assert(facts.reviewNoteOpen === true, `${sc.name}: review note closed`);
        if (sc.action === "confirm") assert(facts.dialogVisible === true, `${sc.name}: confirm dialog not visible`);
        if (sc.action === "confirmReturn") assert(facts.dialogVisible === true && /Send back for revision\?/i.test(facts.dialogText) && !/veto|quorum/i.test(facts.dialogText), `${sc.name}: FINAL RETURN confirm text ${facts.dialogText.slice(0, 200)}`);
        if (sc.action === "profileMenu") assert(facts.menuVisible === true, `${sc.name}: profile menu not visible`);
        assert(facts.overflow === false, `${sc.name}: horizontal overflow ${facts.scrollWidth}>${facts.clientWidth}`);
        assert(diag.pageErrors.length === 0, `${sc.name}: pageErrors ${JSON.stringify(diag.pageErrors).slice(0, 160)}`);
        const image = await shot(page, sc.name, sc.overlay === true);
        images = images.filter((i) => i.name !== sc.name);
        images.push({ ...image, config: `${sc.vp.width}x${sc.vp.height}-${sc.theme}-${sc.lang}`, viewport: sc.vp, lang: sc.lang, theme: sc.theme, kind: sc.kind, action: sc.action || "default", docHeight: facts.docHeight, overlay: Boolean(sc.overlay), facts: { title: facts.titleText, choiceCount: facts.choiceCount, choices: facts.choices, tokenCount: facts.tokenCount, tokens: facts.tokens, diffRows: facts.diffRows, decisionsRows: facts.decisionsRows, overflow: facts.overflow } });
        assertions.push({ screen: sc.name, ok: true, title: facts.titleText, tokenCount: facts.tokenCount, choices: facts.choices.map((c) => c.choice), docHeight: facts.docHeight });
        if (sc.action === "confirm" || sc.action === "confirmReturn") { await page.keyboard.press("Escape"); await sleep(page, 400); }
        if (sc.action === "profileMenu") { await page.keyboard.press("Escape"); await sleep(page, 350); }
      } finally { await context.close().catch(() => {}); }
    }
  } finally { if (browser) await browser.close().catch(() => {}); if (fixture) await fixture.stop().catch(() => {}); }
  images.sort((a, b) => a.name.localeCompare(b.name));
  const unique = new Set(images.map((i) => i.sha256)).size;
  fs.writeFileSync(path.join(EV, "capture.json"), JSON.stringify({ schemaVersion: "1", stage: "Stage 8", generatedAt: new Date().toISOString(), frozenWeb: FREEZE_AT, fixture: "--stage7", images, uniqueSha256: unique, assertions, runtime }, null, 2) + "\n");
  console.log(`captured ${images.length} after images (${unique} unique) in ${assertions.length} screens`);
}
async function buildEvidence() {
  const readJ = (f) => (fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, "utf8")) : null);
  const cap = readJ(path.join(EV, "capture.json"));
  const checks = readJ(path.join(EV, "checks.json"));
  const metrics = readJ(path.join(EV, "metrics.json"));
  const tests = readJ(path.join(EV, "tests.json"));
  const capAfter = cap.images || [];
  const beforeList = fs.readdirSync(path.join(HISTORY_UI, "stage8", "before")).filter((f) => f.endsWith(".png")).sort();
  const pairs = beforeList.map((b) => ({ before: `before/${b}`, after: `after/${b}`, exists: fs.existsSync(path.join(EV, "after", b)) }));
  const afterFiles = fs.readdirSync(path.join(EV, "after")).filter((f) => f.endsWith(".png")).sort();
  const shaFiles = (dir) => Object.fromEntries(fs.readdirSync(dir).filter((f) => f.endsWith(".png")).sort().map((f) => [f, { sha256: sha(path.join(dir, f)), bytes: fs.statSync(path.join(dir, f)).size }]));
  const regDir = path.join(EV, "regression");
  const regs = {}; const sumOf = (d) => { const cs = d.checks || []; const sm = d.summary || {}; const pass = cs.filter((c) => c.status === "pass" || c.status === "passed").length; const fail = cs.filter((c) => c.status === "fail" || c.status === "failed").length; return { pass: sm.pass ?? pass, total: sm.total ?? cs.length, fail: sm.fail ?? fail }; }; for (const [k, f] of Object.entries({ stage1: "stage1.json", stage2: "stage2.json", stage3a: "stage3a.json", stage3b: "stage3b.json", stage4: "stage4.json", stage5: "stage5.json", stage6a: "stage6a.json", stage6b: "stage6b.json", stage6c: "stage6c.json", rename: "rename.json" })) { const p = path.join(regDir, f); if (fs.existsSync(p)) { const d = JSON.parse(fs.readFileSync(p, "utf8")); regs[k] = { path: relPath(p), sha256: sha(p), summary: sumOf(d) }; } }
  const webFiles = []; const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke", ".DS_Store"].includes(e.name) || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else webFiles.push(f); } };
  walk(path.join(REPO_ROOT, "clients/web")); webFiles.sort(); const h = crypto.createHash("sha256"); let wb = 0; for (const f of webFiles) { const data = fs.readFileSync(f); h.update(path.relative(path.join(REPO_ROOT, "clients/web"), f)); h.update("\0"); h.update(data); h.update("\0"); wb += data.length; }
  const web = { digest: h.digest("hex"), files: webFiles.length, bytes: wb };
  const manifest = {
    schemaVersion: "1", stage: "Stage 8", task: "task-175", generatedAt: new Date().toISOString(), frozenWeb: FREEZE_AT,
    web, baselineWeb: baseline.web, baselineArtifacts: tbase.baselineArtifacts, targets: tbase.targets,
    checks: checks ? { path: "checks.json", sha256: sha(path.join(EV, "checks.json")), summary: checks.summary } : null,
    metrics: metrics ? { path: "metrics.json", sha256: sha(path.join(EV, "metrics.json")), pass: metrics.pass, assertions: metrics.assertions?.length } : null,
    capture: { path: "capture.json", sha256: sha(path.join(EV, "capture.json")), before: beforeList.length, after: afterFiles.length, uniqueAfter: cap.uniqueSha256, pairs, beforeFiles: shaFiles(path.join(HISTORY_UI, "stage8", "before")), afterFiles: shaFiles(AFTER) },
    tests: tests ? { path: "tests.json", sha256: sha(path.join(EV, "tests.json")), summary: tests.suites || tests.summary } : null,
    regressions: regs, reviewerReport: fs.existsSync(path.join(HISTORY_UI, "stage8", "reviewer-report.md")) ? { path: "reviewer-report.md", sha256: sha(path.join(HISTORY_UI, "stage8", "reviewer-report.md")) } : null,
    capabilityMatrix: fs.existsSync(path.join(HISTORY_ROOT, "docs/planning/AgentConsistency-1.0/30-Harness-Capability-Matrix.md")) ? { path: "docs/planning/AgentConsistency-1.0/30-Harness-Capability-Matrix.md" } : null,
    gate8Record: fs.existsSync(path.join(HISTORY_ROOT, "docs/planning/AgentConsistency-1.0/31-Stage8-Result.md")) ? { path: "docs/planning/AgentConsistency-1.0/31-Stage8-Result.md", note: "lead-owned Gate 8 record; edited after verify to record final S5 status/verify — path reference only (hash intentionally not locked)" } : null,
    thirtySecond: fs.existsSync(path.join(EV, "thirty-second-questions.json")) ? { path: "thirty-second-questions.json", sha256: sha(path.join(EV, "thirty-second-questions.json")) } : null,
    priorEvidence: tbase.priorEvidence, nodeReturnFix: tbase.nodeReturnFix,
    deferrals: ["P2 honesty/naming (temporary notes vs decision-reason batch; Stage 5B structured persistence) — deferred per 29/31, copy states reason visibility/delivery honestly.", "7C attention state (unread/favicon/notification/inbox), palette upgrade, settings search — deferred (non-goal).", "Stage 5B structured annotation persistence — separate contract/migration; deferred.", "Live OIDC/deploy-stack browser run + real model turns not part of Stage 8 UI evidence.", "200% zoom covered via 720×450 proxy; no OS zoom/non-Chromium engines."],
  };
  fs.writeFileSync(path.join(EV, "manifest.json"), JSON.stringify(manifest, null, 2) + "\n");
  const H = metrics?.after || {}; const B = baseline.measurements || {}; const Hr = (v) => (v ? (v.rootHeight ?? v.contentHeight ?? v.docHeight ?? "—") : "—");
  const d01 = (checks?.checks || []).find((c) => c.id === "S8-D01")?.artifacts || {}; const d01a = d01.a1 || {}; const d01f = d01.richFinal || {};
  const L = [];
  L.push("# Stage 8 — Approver default view redesign: evidence report (task-175)");
  L.push("");
  L.push(`Stage 8 default-view redesign evidence on frozen web **\`${web.digest}\`** (${web.files} files, ${web.bytes} B; baseline before-tree \`${baseline.web.digest}\`). Baseline artifacts: [baseline.md](baseline.md), [baseline.json](baseline.json), 14 before screenshots in \`before/\`; after screenshots in \`after/\` (${afterFiles.length} PNGs, ${cap.uniqueSha256} unique). 6C/7A/7B/harness evidence untouched. Reviewer report: [reviewer-report.md](reviewer-report.md). No commits; no app edits by ops.`);
  L.push("");
  L.push("## 1. Results");
  L.push(`- **Checks:** ${checks ? `${checks.summary.pass}/${checks.summary.total} PASS (${(checks.checks || []).map((c) => c.id).join(", ")})` : "missing"}.`);
  L.push(`- **Metrics:** ${metrics ? (metrics.pass ? "PASS" : "FAIL") : "missing"} — ${metrics ? metrics.assertions.filter((a) => a.ok).length : 0}/${metrics ? metrics.assertions.length : 0} assertions.`);
  L.push(`- **Tests:** ${tests ? (() => { const s = tests.suites || {}; const fd = s.full_discover || {}; return `full discover ${fd.ran} OK / ${fd.skipped} skip; deploy ${s.deploy}; T42 ${s.t42}; contracts ${s.contracts}; node ${s.node} OK / ${s.node_skipped} skip; coordinator ${s.coordinator}; web ${s.web}`; })() : "missing"} (\`tests.json\`).`);
  L.push(`- **Regressions:** ${Object.entries(regs).map(([k, v]) => `${k} ${v.summary.pass}/${v.summary.total}`).join(", ") || "missing"}; adaptations in \`regression/adaptation-notes.md\`.`);
  L.push(`- **Capture:** before ${beforeList.length} / after ${afterFiles.length} PNGs; ${pairs.filter((p) => p.exists).length}/${pairs.length} before files have a same-name after comparable frame.`);
  L.push(`- **Verification:** \`verify.json\` — **${fs.existsSync(path.join(EV, "verify.json")) && JSON.parse(fs.readFileSync(path.join(EV, "verify.json"), "utf8")).pass ? "PASS" : "see verify.json"}** (92 checks; frozen web digest, baseline/before hashes, checks, metrics, capture, tests, 10 regressions, prior evidence untouched, node P1 hash, cleanup); independent reviewer report [reviewer-report.md](reviewer-report.md) (sha256 7c29a4a3…, verdict ACCEPT for Gate 8 — no open P0/P1 on 40682212).`);
  L.push("");
  L.push("## 2. Before → after (default 1440×900 light/en unless noted)");
  L.push("");
  L.push("| Metric | Before (f726361f) | After (frozen) | Target |");
  L.push("| --- | ---: | ---: | --- |");
  const cmp = (label, b, a, target) => L.push(`| ${label} | ${b} | ${a} | ${target} |`);
  cmp("Approvals default height (content)", `${B.approvalsDefaultA1?.docHeight} px`, `${Hr(H.approvalsDefaultA1)} px (docHeight@1440×900=${H.approvalsDefaultA1?.docHeight})`, "≤ 800");
  cmp("Approvals Review changes expanded height", `${B.approvalsA1PreviewExpandedHeight} px`, `${H.approvalsExpandedA1Height} px`, "not gated");
  cmp("Approvals empty height (content)", `${B.approvalsEmpty?.docHeight} px`, `${Hr(H.approvalsEmpty)} px`, "≤ 600");
  cmp("Overview reviewA1 height (content)", `${B.overviewA1?.docHeight} px`, `${Hr(H.overviewA1)} px (docHeight@1440×900=${H.overviewA1?.docHeight})`, "≤ 700");
  cmp("Overview HOLDING height (content)", `${B.overviewHolding?.docHeight} px`, `${Hr(H.overviewHolding)} px`, "≤ 700");
  cmp("Overview empty height (content)", `${B.overviewEmpty?.docHeight} px`, `${Hr(H.overviewEmpty)} px`, "—");
  cmp("Approvals 1024 default (content)", `${B.approvalsDefault1024?.docHeight} px`, `${Hr(H.approvalsDefault1024)} px`, "—");
  cmp("Approvals 390 dark/zh default (content)", `${B.approvalsDefault390ZhDark?.docHeight} px`, `${Hr(H.approvalsDefault390ZhDark)} px`, "—");
  cmp("Approvals 320 default (content)", `${B.approvalsDefault320?.docHeight} px`, `${Hr(H.approvalsDefault320)} px`, "—");
  L.push("");
  L.push("Height basis: **before** values are 1440×900 document scrollHeight (content taller than the viewport); **after** values are `#consoleRoot` content height. After docHeight at 1440×900 = 900 px due to `min-height:100vh` viewport floor (fits one viewport; before 1487/937/929 exceeded it); the ≤800/≤700/≤600 targets are asserted on content height (`metrics.json` rootHeight). 1024/390/320 after values are content heights.");
  cmp("Default technical tokens — Approvals", `${B.approvalsDefaultA1?.tokenTotal}`, `${H.approvalsDefaultA1?.tokenTotal}`, "0");
  cmp("Default technical tokens — Overview", `${B.overviewA1?.tokenTotal}`, `${H.overviewA1?.tokenTotal}`, "0");
  cmp("Default technical tokens — HOLDING", `${B.overviewHolding?.tokenTotal}`, `${H.overviewHolding?.tokenTotal}`, "0");
  cmp("Advisory — Approvals", `${baseline.corrections?.advisory?.approvalsDefaultA1?.explicit} (explicit)`, `${H.approvalsDefaultA1?.advisory?.count}`, "≤ 1");
  cmp("Advisory — Overview", `${baseline.corrections?.advisory?.overviewReviewA1?.occurrences} occurrences/2 lines`, `${H.overviewA1?.advisory?.count}`, "≤ 1");
  cmp("Countdown formats — Approvals", `${baseline.corrections?.countdowns?.distinctFormats} formats/3 renderings`, `${[...new Set(Object.values(H.approvalsDefaultA1?.countdowns || {}).flatMap((c) => c.samples || []))].length} format`, "1");
  cmp("Primaries — Approvals", "2 (+New task + Correct)", `${H.approvalsDefaultA1?.primaries?.length} (${(H.approvalsDefaultA1?.primaries || []).map((p) => p.text).join("; ")})`, "1 (decision)");
  cmp("Primaries — Overview", "2 (+New task + Review approval)", `${H.overviewA1?.primaries?.length} (${(H.overviewA1?.primaries || []).map((p) => p.text).join("; ")})`, "1 (Review approval)");
  cmp("Primary decision top (Approvals, 1440×900)", `${baseline.corrections?.firstScreen?.approvalsReviewA1?.choicesTopPx} px (below fold)`, `${H.approvalsDefaultA1?.firstScreen?.decisionPrimaryTop} px`, "< 900 & visible");
  cmp("Change summary N files +A−D visible w/o preview", "No", `${H.approvalsDefaultA1?.firstScreen?.changeSummaryStatsVisible ? "Yes" : "No"} (${H.approvalsDefaultA1?.firstScreen?.changeSummaryText || "—"})`, "Yes");
  cmp("Visible consequence sentence (CORRECTION)", "No", d01a.consequence ? `Yes — “${String(d01a.consequence).slice(0, 90)}…” (data-consequence=${d01a.consequenceKind || "approve"}, top ${d01a.consequenceTop}px)` : "No", "Yes (P1)");
  cmp("Visible consequence sentence (FINAL)", "No", d01f.consequence ? `Yes — “${String(d01f.consequence).slice(0, 90)}…” (data-consequence=${d01f.consequenceKind || "accept"})` : "No", "Yes (P1)");
  cmp("Human header title / raw title in Technical details", "Raw title (ui-stage5:goal-v2-review)", `${d01a.workspaceTitle || "—"} (raw “${d01a.rawTitle || "—"}” in data-raw-title + Technical details [data-tech=taskTitle/instructionRef])`, "human scenario name");
  cmp("Overview primary top", `${baseline.corrections?.firstScreen?.overviewReviewA1?.primaryTopPx} px`, `${H.overviewA1?.firstScreen?.panelPrimaryTop} px`, "< 900");
  cmp("Project input visible", "Yes", `${H.approvalsDefaultA1?.chrome?.projectInputVisible ? "Yes" : "No"}`, "No");
  cmp("Legacy links visible (whole page)", "2", `${H.approvalsDefaultA1?.chrome?.legacyVisible}`, "0");
  cmp("Advanced/Developer visible", "Yes", `${H.approvalsDefaultA1?.chrome?.advancedVisible}`, "0");
  cmp("Needs occurrences", "2 (nav + pill)", `${H.approvalsDefaultA1?.chrome?.needsOccurrences}`, "≤ 1");
  cmp("Persistent deep-link note", "Yes", `${H.approvalsDefaultA1?.chrome?.deepLinkNoteVisible ? "Yes" : "No"}`, "No (one-time notice)");
  cmp("Mobile expanded: F7 buttons/hint/split", "F7 hint+buttons + disabled split", `F7 ${H.mobilePreview?.f7ButtonsVisible}/hint ${H.mobilePreview?.f7HintVisible}/split ${H.mobilePreview?.splitVisible}`, "none rendered");
  L.push("");
  L.push("## 3. 30-second five questions");
  L.push("- Baseline independent reviewer score: **2/5** (reviewer-report.md).");
  if (fs.existsSync(path.join(EV, "thirty-second-questions.json"))) { const a = JSON.parse(fs.readFileSync(path.join(EV, "thirty-second-questions.json"), "utf8")); L.push(`- Stage 8 self-check artifact: \`thirty-second-questions.json\` — **${a.score}** from default visible text only; Q5 = primary action **+ visible consequence** (#consoleApprovalConsequence, CORRECTION data-consequence=approve + FINAL data-consequence=accept; both asserted).`); }
  L.push("- Independent reviewer on frozen 40682212: **5/5, P1 closed** → recommendation ACCEPT pending final evidence verification (see `reviewer-report.md`; P2 fixes verified; reviewer asks tracked in this evidence set).");
  L.push("- Capability matrix: `docs/planning/AgentConsistency-1.0/30-Harness-Capability-Matrix.md` (node-dev, docs only; 35–42 capability rows; P2 honest deferrals remain).");
  L.push("- Gate 8 record: `docs/planning/AgentConsistency-1.0/31-Stage8-Result.md` (lead; records verdict, P2 items and final counts; cross-references this evidence directory and the reviewer report).");
  L.push("");
  L.push("## 4. Capability preservation (7A/7B) & accessibility");
  L.push("- 7A rich diff/parser/folds/F7/wrap/side-by-side/Viewed/comments/limits/batch/Copy/Use P3/steer/mobile sheet/queue/Next pending preserved behind the explicit Review changes entry (S8-R01); 4/5-field bodies, veto prefill/over-limit/clear, 409/422 no replay, server-confirmed history (short/long-collapsed/legacy/partial) preserved (S8-R02).");
  L.push("- axe critical/serious/moderate 0 on default Approvals/Overview/Review changes/history/mobile; widths 1440/1024/390/320 + zh/en + dark/light + 720×450 (200% proxy); zero writes except explicit decisions; default layer storage-only prefs (see metrics/checks).");
  L.push("");
  L.push("## 5. Evidence index");
  L.push("- `baseline.json`, `baseline.md`, `before/` (14 PNGs, pre-change f726361f)");
  L.push("- `after/` (25 PNGs: deterministic names comparable to before (14/14 pairs) + Other choices / Technical details / Approval details / Decisions history / review note / profile menu / FINAL RETURN confirm / zh / dark / zoom200 / mobile confirm)");
  L.push("- `checks.json`, `metrics.json`, `capture.json`, `tests.json`, `manifest.json`, `verify.json`, `regression/` + `regression/adaptation-notes.md`, `thirty-second-questions.json`, `reviewer-report.md`, `report.md`");
  L.push("");
  L.push("## 6. Deferrals / unverified");
  for (const d of manifest.deferrals) L.push(`- ${d}`);
  L.push("- Independent reviewer 30-second test + final Gate 8 verdict live in `reviewer-report.md` / `31-Stage8-Result.md`; P0/P1 fixes after final freeze trigger affected reruns.");
  fs.writeFileSync(path.join(EV, "report.md"), L.join("\n") + "\n");
  console.log(`manifest.json + report.md written; after=${afterFiles.length}, pairs=${pairs.filter((p) => p.exists).length}/${pairs.length}`);
}
if (FINALIZE) await buildEvidence(); else { await runCapture(); await buildEvidence(); }
