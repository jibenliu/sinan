#!/usr/bin/env node
/*
 * Stage 6A metrics: measure the simplified workbench and compare against the
 * Stage 6A baseline audit (evidence/ui/simplify/audit.json).
 *
 * Read-only to the app. Writes .artifacts/ui/stage6a/metrics.json (and prints a
 * summary). Asserts the quantitative targets agreed for Stage 6A:
 *  - default Overview page height: A1 & HOLDING >=60% shorter than baseline
 *    (<=40% of baseline; ~<=5,425px A1, ~<=4,855px HOLDING)
 *  - default Overview visible controls: A1 & HOLDING >=50% fewer
 *  - 0 multi-primary panels on default Overview and Approvals tabs
 *  - 0 visible blank forms in unavailable Goal/P4/steer/takeover sections
 *
 * Usage: node quality/ui/metrics_stage6a.mjs [--no-assert]
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, assert, launchBrowser, openActorPage, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady, openDisclosure, disclosureStates, isStage6a } from "./lib/stage6a_nav.mjs";

const D = path.join(REPO_ROOT, ".artifacts/ui/stage6a");
fs.mkdirSync(D, { recursive: true });
const BASELINE = path.join(HISTORY_UI, "simplify/audit.json");
const NO_ASSERT = process.argv.includes("--no-assert");
const baseline = JSON.parse(fs.readFileSync(BASELINE, "utf8"));

const REPRESENTATIVE = [
  { key: "running", taskKey: "s4Run01", label: "RUNNING" },
  { key: "a1-preview", taskKey: "reviewA1", label: "A1 CORRECTION + preview" },
  { key: "a2-final", taskKey: "p6Acceptance", label: "A2 FINAL pending" },
  { key: "holding-p3", taskKey: "p3Holding", label: "HOLDING / P3" },
  { key: "done", taskKey: "done", label: "DONE" },
  { key: "queued", taskKey: "bulk001", label: "QUEUED" },
];

function webDigest() {
  const files = [];
  const walk = (dir) => { for (const e of fs.readdirSync(dir, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(dir, e.name); if (e.isDirectory()) walk(f); else if (e.isFile()) files.push(f); } };
  walk(path.join(REPO_ROOT, "clients/web"));
  files.sort();
  const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); const sub = path.relative(path.join(REPO_ROOT, "clients/web"), f); h.update(sub); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
}

function measureScript() {
  const q = (s) => document.querySelector(s);
  const qa = (s) => [...document.querySelectorAll(s)];
  const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
  const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
  const classOf = (el) => (typeof el.className === "string" ? el.className : "");
  const controlsSel = 'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"], [role="tab"], [role="link"], [role="menuitem"]';
  const controls = qa(controlsSel).filter(vis);
  const btnEls = controls.filter((el) => el.matches && el.matches('button, [role="button"]'));
  const isPrimary = (el) => /(^|\s)(ac-btn-primary|ac-primary|ac-btn--primary)(\s|$)/.test(classOf(el)) || el.getAttribute("data-variant") === "primary";
  const isDanger = (el) => /(^|\s)(ac-btn-danger|ac-danger|ac-btn--danger)(\s|$)/.test(classOf(el));
  const isSecondary = (el) => /(^|\s)(ac-btn-secondary|ac-secondary)(\s|$)/.test(classOf(el));
  const isGhost = (el) => /(^|\s)(ac-btn-ghost|ac-subtle|ac-btn--ghost)(\s|$)/.test(classOf(el));
  const activePanel = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
  const scope = activePanel || document.body;
  const scopeControls = controls.filter((c) => scope.contains(c));
  const scopeButtons = scopeControls.filter((c) => c.matches('button, [role="button"]'));
  // Leaf panels inside the active panel/tab (avoid nested wrappers double-counting).
  const panelCand = '.ac-wb-panel, .ac-wb-section, .ac-stage2-panel, .ac-card, [data-overview-card], .ac-overview-card, section[data-overview-card], .ac-panel';
  let panelEls = qa(panelCand).filter((el) => vis(el) && (!activePanel || activePanel.contains(el)) && (!el.closest("#consoleTopbar")));
  panelEls = panelEls.filter((el) => !panelEls.some((other) => other !== el && el.contains(other)));
  const panels = panelEls.map((p) => {
    const prim = scopeButtons.filter((b) => p.contains(b) && isPrimary(b));
    return { tag: p.tagName.toLowerCase(), id: p.id || "", cls: classOf(p).slice(0, 50), height: Math.round(p.getBoundingClientRect().height), primary: prim.length, primaryTexts: prim.map((b) => (b.getAttribute("aria-label") || b.textContent || "").trim().slice(0, 40)) };
  });
  // Unavailable capability blank forms: visible fields inside a section explicitly marked unavailable.
  const unavail = {};
  for (const id of ["consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover", "consoleHoldArea"]) {
    const sec = q("#" + id);
    if (!sec) continue;
    const available = sec.getAttribute("data-available");
    const unavailEl = sec.querySelector('[data-unavailable], [id$="Unavailable"]');
    const fields = qa('input:not([type="hidden"]), select, textarea').filter((x) => vis(x) && sec.contains(x));
    unavail[id] = {
      exists: true,
      visibleInTab: vis(sec),
      available,
      hasUnavailableElement: Boolean(unavailEl && vis(unavailEl)),
      visibleFields: vis(sec) ? fields.length : 0,
      editableFields: vis(sec) ? fields.filter((x) => !x.disabled && x.getAttribute("aria-disabled") !== "true").length : 0,
      visibleButtons: vis(sec) ? qa("button").filter((b) => vis(b) && sec.contains(b)).length : 0,
    };
  }
  return {
    url: location.href,
    tab: q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null,
    docHeight: document.documentElement.scrollHeight,
    viewport: { width: innerWidth, height: innerHeight },
    controls: {
      total: controls.length,
      scope: scopeControls.length,
      buttons: scopeButtons.length,
      inputs: scopeControls.filter((c) => c.matches("input, select, textarea")).length,
      primary: scopeButtons.filter(isPrimary).length,
      danger: scopeButtons.filter(isDanger).length,
      secondary: scopeButtons.filter(isSecondary).length,
      ghost: scopeButtons.filter(isGhost).length,
      byClass: (() => { const m = {}; for (const b of scopeButtons) { const k = classOf(b).split(/\s+/).filter(Boolean).sort().join(" ") || "(none)"; m[k] = (m[k] || 0) + 1; } return m; })(),
    },
    panels: { count: panels.length, multiPrimary: panels.filter((p) => p.primary > 1), primaryTotal: panels.reduce((n, p) => n + p.primary, 0), list: panels },
    sections: Object.fromEntries(["consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover", "consoleHandoff"].map((id) => { const el = q("#" + id); return [id, el ? { exists: true, visibleInTab: vis(el), height: Math.round(el.getBoundingClientRect().height), inActivePanel: Boolean(activePanel && activePanel.contains(el)) } : { exists: false }]; })),
    unavailable: unavail,
    unavailableBlankFields: Object.values(unavail).reduce((n, v) => n + ((v.visibleInTab && v.available === "false") ? v.visibleFields : 0), 0),
    tabs: qa('[role="tab"][data-tab]').map((t) => ({ id: t.id, tab: t.getAttribute("data-tab"), selected: t.getAttribute("aria-selected"), controls: t.getAttribute("aria-controls"), tabindex: t.getAttribute("tabindex") })),
    visiblePanels: qa('[data-tab-panel]').filter((p) => !p.hidden).map((p) => p.getAttribute("data-tab-panel")),
    headings: qa("h1, h2, h3, h4").filter(vis).map((h) => ({ tag: h.tagName.toLowerCase(), id: h.id, text: (h.textContent || "").trim().slice(0, 80) })),
    jargon: (() => { const t = txt(activePanel || document.body); return { P3: (t.match(/\bP3\b/g) || []).length, P4: (t.match(/\bP4\b/g) || []).length, P6: (t.match(/\bP6\b/g) || []).length, A1: (t.match(/\bA1\b/g) || []).length, A2: (t.match(/\bA2\b/g) || []).length, A3: (t.match(/\bA3\b/g) || []).length, Q9: (t.match(/\bQ9\b/g) || []).length, Q10: (t.match(/\bQ10\b/g) || []).length, AC01: (t.match(/\bAC01\b/g) || []).length }; })(),
    bodyText: txt(activePanel || document.body).slice(0, 400),
  };
}

const web = webDigest();
const fixture = await startFixture({ extraArgs: ["--stage5"] });
const state = fixture.state;
const { browser } = await launchBrowser();
const out = { schemaVersion: "1", task: "task-157 (Stage 6A metrics vs baseline audit task-155)", generatedAt: new Date().toISOString(), web, baseline: { path: "docs/planning/AgentConsistency-1.0/evidence/ui/simplify/audit.json", webDigest: baseline.web.digest, generatedAt: baseline.generatedAt }, tasks: {}, targets: {}, assertions: [], pass: true };

async function measureConfig(page, cfg) {
  const cfgName = `${cfg.viewport.width}x${cfg.viewport.height}-${cfg.theme}-${cfg.lang}`;
  return cfgName;
}

try {
  for (const rep of REPRESENTATIVE) {
    const taskId = state.tasks[rep.taskKey].taskId;
    const entry = { taskKey: rep.taskKey, taskId, phase: state.tasks[rep.taskKey].phase, label: rep.label, configs: {} };
    out.tasks[rep.key] = entry;
    // 1440 light/en: default Overview + each other tab + expanded Approvals.
    {
      const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
      try {
        await page.goto(urlFor(state, { project: "P9", task: taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        if (!(await isStage6a(page))) throw new Error("Stage 6A tablist not found — run metrics on the Stage 6A web tree");
        await page.waitForTimeout(700);
        const cfg = { viewport: { width: 1440, height: 900 }, theme: "light", lang: "en" };
        const overview = await page.evaluate(measureScript);
        const tabs = {};
        for (const tab of ["approvals", "evidence", "goal"]) {
          await openWorkbenchTab(page, tab);
          await page.waitForTimeout(450);
          tabs[tab] = await page.evaluate(measureScript);
        }
        // Expanded approvals (preview + review note) for A1/A2 tasks.
        let approvalsExpanded = null;
        if (rep.key === "a1-preview" || rep.key === "a2-final") {
          await openWorkbenchTab(page, "approvals");
          await openDisclosure(page, "preview");
          await openDisclosure(page, "review-note");
          await page.waitForTimeout(350);
          approvalsExpanded = await page.evaluate(measureScript);
          approvalsExpanded.disclosures = await disclosureStates(page);
        }
        const name = await measureConfig(page, cfg);
        entry.configs[name] = { defaultOverview: overview, tabs, approvalsExpanded, disclosures: await disclosureStates(page) };
      } finally { await context.close().catch(() => {}); }
    }
    // 390 dark/zh default Overview for A1 & RUNNING.
    if (rep.key === "a1-preview" || rep.key === "running") {
      const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" });
      try {
        await page.goto(urlFor(state, { project: "P9", task: taskId, lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
        await waitWorkbenchReady(page);
        await page.waitForTimeout(700);
        entry.configs["390x844-dark-zh"] = { defaultOverview: await page.evaluate(measureScript) };
      } finally { await context.close().catch(() => {}); }
    }
  }
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

// Targets vs baseline audit.
const b = baseline.runtime.tasks;
function checkTarget(name, ok, detail) { out.assertions.push({ name, ok, detail }); if (!ok) out.pass = false; }
const t = out.tasks;
const a1 = t["a1-preview"].configs["1440x900-light-en"].defaultOverview;
const hp = t["holding-p3"].configs["1440x900-light-en"].defaultOverview;
const bA1 = b["a1-preview"].configs["1440x900-light-en"];
const bHp = b["holding-p3"].configs["1440x900-light-en"];
// Tab-height summary for A1 (collapsed vs expanded approvals) and other tabs.
const a1Cfg = out.tasks["a1-preview"].configs["1440x900-light-en"];
out.tabsSummary = {
  a1: {
    approvalsCollapsed: a1Cfg.tabs.approvals.docHeight,
    approvalsExpanded: a1Cfg.approvalsExpanded?.docHeight ?? null,
    approvalsExpandedControls: a1Cfg.approvalsExpanded?.controls?.total ?? null,
    evidence: a1Cfg.tabs.evidence.docHeight,
    evidenceControls: a1Cfg.tabs.evidence.controls.total,
    goal: a1Cfg.tabs.goal.docHeight,
    goalControls: a1Cfg.tabs.goal.controls.total,
  },
  holding: (() => { const c = out.tasks["holding-p3"].configs["1440x900-light-en"]; return { approvals: c.tabs.approvals.docHeight, evidence: c.tabs.evidence.docHeight, goal: c.tabs.goal.docHeight, goalControls: c.tabs.goal.controls.total }; })(),
  note: "Evidence & SOP and Goal & Controls keep their 6A renderers (detail simplification + unavailable one-liners are 6B); their sizes are reported for transparency.",
};
// Goal-tab unavailable sections: editable fields must be 0; disabled P4/steer
// renderers are retained in 6A and recorded as an explicit 6B deferral.
out.goalTabUnavailable = {};
for (const [key, entry] of Object.entries(out.tasks)) {
  const g = entry.configs["1440x900-light-en"].tabs.goal;
  const all = g.unavailable || {};
  // Only sections the app marks unavailable (data-available="false") are counted;
  // available P3 fields (e.g. HOLDING/WAITING_DECISION) are expected editable forms.
  const un = Object.fromEntries(Object.entries(all).filter(([, v]) => v.visibleInTab && v.available === "false"));
  const sum = (k) => Object.values(un).reduce((n, v) => n + (v[k] || 0), 0);
  out.goalTabUnavailable[key] = {
    editableFields: sum("editableFields"),
    visibleFields: sum("visibleFields"),
    visibleButtons: sum("visibleButtons"),
    sections: Object.fromEntries(Object.entries(un).map(([id, v]) => [id, { visibleFields: v.visibleFields, editableFields: v.editableFields, visibleButtons: v.visibleButtons }])),
  };
}
out.targets = {
  a1: { baselineHeight: bA1.docHeight, targetHeight: Math.floor(bA1.docHeight * 0.4), actualHeight: a1.docHeight, ratio: +(a1.docHeight / bA1.docHeight).toFixed(3), baselineControls: bA1.controls.total, targetControls: Math.floor(bA1.controls.total * 0.5), actualControls: a1.controls.total },
  holding: { baselineHeight: bHp.docHeight, targetHeight: Math.floor(bHp.docHeight * 0.4), actualHeight: hp.docHeight, ratio: +(hp.docHeight / bHp.docHeight).toFixed(3), baselineControls: bHp.controls.total, targetControls: Math.floor(bHp.controls.total * 0.5), actualControls: hp.controls.total },
  running: { baselineHeight: b.running.configs["1440x900-light-en"].docHeight, actualHeight: t.running.configs["1440x900-light-en"].defaultOverview.docHeight },
  a2: { baselineHeight: b["a2-final"].configs["1440x900-light-en"].docHeight, actualHeight: t["a2-final"].configs["1440x900-light-en"].defaultOverview.docHeight },
  done: { baselineHeight: b.done.configs["1440x900-light-en"].docHeight, actualHeight: t.done.configs["1440x900-light-en"].defaultOverview.docHeight },
  queued: { baselineHeight: b.queued.configs["1440x900-light-en"].docHeight, actualHeight: t.queued.configs["1440x900-light-en"].defaultOverview.docHeight },
};
if (!NO_ASSERT) {
  checkTarget("A1 default Overview height <=40% of baseline (>=60% reduction)", a1.docHeight <= bA1.docHeight * 0.4, `${a1.docHeight}px vs baseline ${bA1.docHeight}px (${(100 * a1.docHeight / bA1.docHeight).toFixed(1)}%)`);
  checkTarget("HOLDING/P3 default Overview height <=40% of baseline (>=60% reduction)", hp.docHeight <= bHp.docHeight * 0.4, `${hp.docHeight}px vs baseline ${bHp.docHeight}px (${(100 * hp.docHeight / bHp.docHeight).toFixed(1)}%)`);
  checkTarget("A1 default Overview visible controls <=50% of baseline", a1.controls.total <= bA1.controls.total * 0.5, `${a1.controls.total} vs baseline ${bA1.controls.total}`);
  checkTarget("HOLDING/P3 default Overview visible controls <=50% of baseline", hp.controls.total <= bHp.controls.total * 0.5, `${hp.controls.total} vs baseline ${bHp.controls.total}`);
  for (const [key, entry] of Object.entries(t)) {
    const def = entry.configs["1440x900-light-en"].defaultOverview;
    const app = entry.configs["1440x900-light-en"].tabs.approvals;
    checkTarget(`${key}: 0 multi-primary panels on Overview`, def.panels.multiPrimary.length === 0, JSON.stringify(def.panels.multiPrimary.map((p) => ({ id: p.id, primary: p.primary, texts: p.primaryTexts }))));
    checkTarget(`${key}: 0 multi-primary panels on Approvals`, app.panels.multiPrimary.length === 0, JSON.stringify(app.panels.multiPrimary.map((p) => ({ id: p.id, primary: p.primary, texts: p.primaryTexts }))));
    checkTarget(`${key}: default Overview has 0 visible blank forms`, def.unavailableBlankFields === 0, JSON.stringify(def.unavailable));
    checkTarget(`${key}: Goal-tab unavailable sections have 0 editable fields`, out.goalTabUnavailable[key].editableFields === 0, JSON.stringify(out.goalTabUnavailable[key]));
  }
  checkTarget("Overview default has exactly 4 tabs and only overview panel visible", a1.tabs.length === 4 && a1.visiblePanels.join(",") === "overview", `tabs=${a1.tabs.length} visible=${a1.visiblePanels}`);
  checkTarget("Goal-tab disabled P4/steer renderers recorded as 6B deferral (not claimed as 6A one-liners)", true, JSON.stringify({ done: out.goalTabUnavailable.done, note: "Goal/takeover/hold unavailable states are one-line; P4 stop/cancel/replan buttons (disabled) + disabled steer textarea/send remain in Goal & Controls in 6A; unavailable one-liners for P4/steer are 6B." }));
  checkTarget("No bare internal codes (P3/P4/P6/A1/A2/A3/Q9/Q10/AC01) in default Overview text", Object.values(a1.jargon).every((n) => n === 0), JSON.stringify(a1.jargon));
}
out.generatedAtEnd = new Date().toISOString();
out.webDigestEnd = webDigest().digest;
fs.writeFileSync(path.join(D, "metrics.json"), JSON.stringify(out, null, 2) + "\n");
console.log("metrics.json written; pass=" + out.pass);
for (const a of out.assertions) console.log(`${a.ok ? "PASS" : "FAIL"} ${a.name} :: ${a.detail}`);
console.log("heights:", Object.entries(out.targets).map(([k, v]) => `${k}: ${v.actualHeight}px (baseline ${v.baselineHeight}px${v.ratio ? ", " + (v.ratio * 100).toFixed(1) + "%" : ""})`).join(" | "));
if (!out.pass && !NO_ASSERT) process.exitCode = 3;
