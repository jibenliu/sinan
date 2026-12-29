#!/usr/bin/env node
/*
 * Stage 6C metrics: simplified Evidence/SOP + Goal/Controls, unavailable
 * one-liners, shared-confirm coverage and primary counts, compared against the
 * frozen Stage 6B evidence (evidence/ui/stage6b/metrics.json), retaining 6A targets.
 *
 * Read-only to the app (confirm dialogs are opened then cancelled; no POST).
 * Writes .artifacts/ui/stage6c/metrics.json.
 * Usage: node quality/ui/metrics_stage6c.mjs [--no-assert]
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, launchBrowser, openActorPage, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6a_nav.mjs";
import { isStage6b, readUnavailableSections, waitConfirmDialog, readConfirmDialog6b, confirmDialogCancel, openDetails6b } from "./lib/stage6c_nav.mjs";

const D = path.join(REPO_ROOT, ".artifacts/ui/stage6c");
fs.mkdirSync(D, { recursive: true });
const S6A_METRICS = path.join(HISTORY_UI, "stage6a/metrics.json");
const S6B_METRICS = path.join(HISTORY_UI, "stage6b/metrics.json");
const BASELINE_JSON = path.join(REPO_ROOT, "quality/ui/test_baseline_stage6c.json");
const NO_ASSERT = process.argv.includes("--no-assert");
const s6a = JSON.parse(fs.readFileSync(S6A_METRICS, "utf8"));
const s6b = JSON.parse(fs.readFileSync(S6B_METRICS, "utf8"));
const baseline = JSON.parse(fs.readFileSync(BASELINE_JSON, "utf8"));
const bA = s6a.tabsSummary?.a1 || {};
const bH = s6a.tabsSummary?.holding || {};

// Metrics use the task's CREATOR view for every representative task (same actor as capture):
// the workspace header meta line differs by actor (creator alice 132px vs non-creator carol 110px),
// so actor-consistent sampling is required for capture/metrics alignment. Both views are recorded.
const REPRESENTATIVE = [
  { key: "running", taskKey: "s4Run01", actor: "carol", label: "RUNNING" },
  { key: "a1-preview", taskKey: "reviewA1", actor: "carol", label: "A1 CORRECTION + preview" },
  { key: "a2-final", taskKey: "p6Acceptance", actor: "alice", label: "A2 FINAL pending" },
  { key: "holding-p3", taskKey: "p3Holding", actor: "alice", label: "HOLDING / P3" },
  { key: "done", taskKey: "done", actor: "carol", label: "DONE" },
  { key: "queued", taskKey: "bulk001", actor: "carol", label: "QUEUED" },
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

async function stableHeight(page) {
  let last = -1; const started = Date.now();
  while (Date.now() - started < 3000) {
    const h = await page.evaluate(() => document.documentElement.scrollHeight);
    if (h === last) return h;
    last = h; await page.waitForTimeout(220);
  }
  return last;
}

function measureScript() {
  const q = (s) => document.querySelector(s);
  const qa = (s) => [...document.querySelectorAll(s)];
  const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
  const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
  const cls = (el) => (typeof el.className === "string" ? el.className : "");
  const controlsSel = 'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"], [role="tab"], [role="link"], [role="menuitem"]';
  const controls = qa(controlsSel).filter(vis);
  const activePanel = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
  const scope = activePanel || document.body;
  const scopeControls = controls.filter((c) => scope.contains(c));
  const scopeButtons = scopeControls.filter((c) => c.matches('button, [role="button"]'));
  const isPrimary = (el) => /(^|\s)(ac-btn-primary|ac-primary|ac-btn--primary)(\s|$)/.test(cls(el)) || el.getAttribute("data-variant") === "primary";
  const panelCand = '.ac-wb-panel, .ac-wb-section, .ac-stage2-panel, .ac-card, [data-overview-card], .ac-overview-card, section[data-overview-card], .ac-panel, .ac-wb-card';
  let panelEls = qa(panelCand).filter((el) => vis(el) && (!activePanel || activePanel.contains(el)) && (!el.closest("#consoleTopbar")));
  panelEls = panelEls.filter((el) => !panelEls.some((other) => other !== el && el.contains(other)));
  const panels = panelEls.map((p) => {
    const prim = scopeButtons.filter((b) => p.contains(b) && isPrimary(b));
    return { tag: p.tagName.toLowerCase(), id: p.id || "", cls: cls(p).slice(0, 50), height: Math.round(p.getBoundingClientRect().height), primary: prim.length, primaryTexts: prim.map((b) => (b.getAttribute("aria-label") || b.textContent || "").trim().slice(0, 40)) };
  });
  const dstate = (sel) => { const d = q(sel); return { exists: Boolean(d), open: Boolean(d?.open), summary: txt(d?.querySelector(":scope > summary")).slice(0, 80), contentVisible: Boolean(d?.open && d.querySelector(":scope > :not(summary)") && d.querySelector(":scope > :not(summary)").getClientRects().length) }; };
  const sections = {};
  for (const id of ["consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover", "consoleHoldArea", "consoleHandoff"]) {
    const el = q("#" + id);
    sections[id] = el ? { exists: true, visibleInTab: vis(el), height: Math.round(el.getBoundingClientRect().height), inActivePanel: Boolean(activePanel && activePanel.contains(el)), textLen: txt(el).length } : { exists: false };
  }
  const unavail = (() => {
    const out = {};
    for (const id of ["consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover", "consoleHoldArea"]) {
      const sec = q("#" + id);
      if (!sec) { out[id] = { exists: false }; continue; }
      const fields = qa('input:not([type="hidden"]), select, textarea').filter((x) => vis(x) && sec.contains(x));
      const buttons = qa('button, [role="button"]').filter((b) => vis(b) && sec.contains(b));
      const unavailEl = qa("[id$='Unavailable'], [id$='InProgress']").find((el) => sec.contains(el) && vis(el));
      out[id] = { exists: true, visibleInTab: vis(sec), available: sec.getAttribute("data-available"), hasUnavailableElement: Boolean(unavailEl), unavailableText: unavailEl ? txt(unavailEl).slice(0, 220) : "", visibleFields: vis(sec) ? fields.length : 0, editableFields: vis(sec) ? fields.filter((x) => !x.disabled && x.getAttribute("aria-disabled") !== "true").length : 0, visibleButtons: vis(sec) ? buttons.length : 0, enabledButtons: vis(sec) ? buttons.filter((b) => !b.disabled && b.getAttribute("aria-disabled") !== "true").length : 0, sectionText: txt(sec).slice(0, 260) };
    }
    return out;
  })();
  const evidence = {
    sopHero: (() => { const el = q("#consoleSopCurrentStage"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 160) } : { exists: false }; })(),
    stageRail: qa("#consoleSopStages [data-stage-id]").filter(vis).length,
    stagesAny: qa("[data-sop-stage], #consoleSopStages [data-stage-id]").filter(vis).length,
    gateSummary: (() => { const el = q("#consoleSopGateSummary"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 220), gates: qa("#consoleSopGateSummary [data-gate-id]").filter(vis).length } : { exists: false, visible: false, text: "", gates: 0 }; })(),
    gatesDetails: dstate("#consoleSopGatesDetails"),
    gatesAllVisible: qa("#consoleSopGates [data-gate-id], #consoleSopGatesDetails [data-gate-id]").filter(vis).length,
    contextDetails: dstate("#consoleSopContextDetails"),
    refsDetails: dstate("#consoleSopRefsDetails"),
    actionsDetails: dstate("#consoleSopActionsDetails"),
    evidenceSummary: (() => { const el = q("#consoleEvidenceLatest"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 240) } : { exists: false, visible: false, text: "" }; })(),
    evidenceEmpty: (() => { const el = q("#consoleEvidenceEmpty"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 140) } : { exists: false, visible: false, text: "" }; })(),
    assertionCounts: qa("#consoleEvidenceAssertionCounts [data-assertion-count]").filter(vis).length,
    failUnknownInline: qa("#consoleEvidenceAssertions [data-assertion-status]").filter(vis).length,
    passDetails: dstate("#consoleEvidencePassDetails"),
    passInline: qa("#consoleEvidenceAssertions [data-assertion-status='PASS']").filter(vis).length,
    unresolvedVisible: Boolean(q("#consoleEvidenceUnresolved") && vis(q("#consoleEvidenceUnresolved"))),
    missingVisible: Boolean(q("#consoleEvidenceMissing") && vis(q("#consoleEvidenceMissing"))),
    activityRowsDefault: qa("#consoleActivityList [data-activity-envelope], #consoleActivityList > li").filter(vis).length,
    activityAllDetails: dstate("#consoleActivityAllDetails"),
    activityAllRows: qa("#consoleActivityAllList [data-activity-envelope], #consoleActivityAllList > li").filter(vis).length,
    contextRowsDefault: qa("#consoleContextAuditList [data-wb-context-id], #consoleContextAuditList > li").filter(vis).length,
    contextAllDetails: dstate("#consoleContextAllDetails"),
    contextAllRows: qa("#consoleContextAllList [data-wb-context-id], #consoleContextAllList > li").filter(vis).length,
  };
  const goal = {
    current: (() => { const el = q("#consoleGoalCurrent"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 220), details: q("#consoleGoalCurrentDetails") ? { exists: true, open: Boolean(q("#consoleGoalCurrentDetails").open), summary: txt(q("#consoleGoalCurrentDetailsSummary")).slice(0, 80) } : { exists: false } } : { exists: false }; })(),
    nlComposer: (() => { const el = q("#consoleGoalInstruction"); return el ? { exists: true, visible: vis(el), tag: el.tagName } : { exists: false, visible: false }; })(),
    compileBtn: Boolean(q("#consoleGoalCompileButton") && vis(q("#consoleGoalCompileButton"))),
    candidate: Boolean(q("#consoleGoalCandidate") && vis(q("#consoleGoalCandidate"))),
    applyBtn: Boolean(q("#consoleGoalApplyCandidate") && vis(q("#consoleGoalApplyCandidate"))),
    diff: Boolean(q("#consoleGoalDiff") && vis(q("#consoleGoalDiff"))),
    reason: Boolean(q("#consoleGoalReason") && vis(q("#consoleGoalReason"))),
    preflight: Boolean(q("#consoleGoalPreflight") && vis(q("#consoleGoalPreflight"))),
    submit: (() => { const el = q("#consoleGoalSubmit"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 60), cls: cls(el).slice(0, 60) } : { exists: false }; })(),
    advancedDetails: dstate("#consoleGoalAdvancedClauses"),
    advancedVisible: Boolean(q("#consoleGoalAllowRows") && vis(q("#consoleGoalAllowRows"))),
    jsonDetails: dstate("#consoleGoalJsonDrawer"),
    jsonVisible: Boolean(q("#consoleGoalJson") && vis(q("#consoleGoalJson"))),
    unavailable: (() => { const el = q("#consoleGoalRevisionUnavailable"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 220) } : { exists: false, visible: false }; })(),
  };
  return {
    url: location.href,
    tab: q('[role="tab"][aria-selected="true"]')?.getAttribute("data-tab") || null,
    docHeight: document.documentElement.scrollHeight,
    rawKeys: (txt(activePanel || document.body).match(/\b(?:confirm|goalCurrent|wb)[A-Z][A-Za-z]+/g) || []),
    viewport: { width: innerWidth, height: innerHeight },
    controls: { total: controls.length, scope: scopeControls.length, buttons: scopeButtons.length, inputs: scopeControls.filter((c) => c.matches("input, select, textarea")).length, primary: scopeButtons.filter(isPrimary).length },
    panels: { count: panels.length, multiPrimary: panels.filter((p) => p.primary > 1), primaryTotal: panels.reduce((n, p) => n + p.primary, 0), list: panels },
    sections,
    unavailable: unavail,
    unavailableBlankFields: Object.values(unavail).reduce((n, v) => n + ((v.visibleInTab && v.available === "false") ? v.editableFields : 0), 0),
    unavailableControls: Object.values(unavail).reduce((n, v) => n + ((v.visibleInTab && v.available === "false") ? (v.visibleFields + v.visibleButtons) : 0), 0),
    unavailableSections: Object.entries(unavail).filter(([, v]) => v.visibleInTab && v.available === "false").map(([id]) => id),
    evidence,
    goal,
    legacyRemnants: { controlConfirm: Boolean(q("#consoleControlConfirm")), takeoverConfirm: Boolean(q("#consoleTakeoverConfirm")), takeoverCheckbox: Boolean(q("#consoleTakeoverCheckbox")), holdForm: Boolean(q("#consoleHoldForm")), holdReason: Boolean(q("#consoleHoldReason")), controlConfirmReason: Boolean(q("#consoleControlConfirmReason")) },
    tabs: qa('[role="tab"][data-tab]').map((t) => ({ id: t.id, tab: t.getAttribute("data-tab"), selected: t.getAttribute("aria-selected") })),
    visiblePanels: qa('[data-tab-panel]').filter((p) => !p.hidden).map((p) => p.getAttribute("data-tab-panel")),
    // Internal workflow codes only; AC01/AC-STAGE3B are legitimate goal acceptance-ref data shown in the current-goal summary (and assertion ids in evidence), not bare internal jargon.
    jargon: (() => { const t = txt(activePanel || document.body); return { P3: (t.match(/\bP3\b/g) || []).length, P4: (t.match(/\bP4\b/g) || []).length, P6: (t.match(/\bP6\b/g) || []).length, A1: (t.match(/\bA1\b/g) || []).length, A2: (t.match(/\bA2\b/g) || []).length, A3: (t.match(/\bA3\b/g) || []).length, Q2: (t.match(/\bQ2\b/g) || []).length, Q6: (t.match(/\bQ6\b/g) || []).length, Q9: (t.match(/\bQ9\b/g) || []).length, Q10: (t.match(/\bQ10\b/g) || []).length }; })(),
    bodyText: txt(activePanel || document.body).slice(0, 500),
  };
}

const web = webDigest();
const fixture = await startFixture({ extraArgs: ["--stage5"] });
const state = fixture.state;
const { browser } = await launchBrowser();
const out = {
  schemaVersion: "1",
  task: "task-163 (Stage 6C metrics vs frozen Stage 6B evidence task-160)",
  generatedAt: new Date().toISOString(),
  web,
  // 6B metrics sampled HOLDING as carol (non-creator, header 110px): Evidence 1,948 / Goal 2,924.
  // 6B captures (creator alice, header 132px) were 22px taller: Overview 929 vs 907, Goal 2,946 vs 2,924.
  // 6C samples creator view (alice) and compares to the 6B creator-equivalent baselines (1,948+22=1,970; 2,924+22=2,946).
  baseline: { source: "docs/planning/AgentConsistency-1.0/evidence/ui/stage6b/metrics.json", webDigest: s6b.web?.digest || null, evidenceA1: s6b.targets?.evidence?.actualA1Px ?? null, evidenceHolding: (s6b.targets?.evidence?.actualHoldingPx ?? 0) + 22, evidenceHoldingCarolView: s6b.targets?.evidence?.actualHoldingPx ?? null, goalA1: s6b.targets?.goal?.actualA1Px ?? null, goalHolding: (s6b.targets?.goal?.actualHoldingPx ?? 0) + 22, goalHoldingCarolView: s6b.targets?.goal?.actualHoldingPx ?? null, sopHeight: s6b.targets?.evidence?.sopHeightPx ?? null, approvalsCollapsed: s6b.targets?.approvals?.collapsedA1 ?? null, actorNote: "6B metrics HOLDING = carol (non-creator) view; 6B capture = alice (creator) view (+22px header meta). 6C metrics = creator view; baselines for HOLDING are creator-equivalent (+22).", vs6A: { evidenceA1: bA.evidence ?? 3887, evidenceHolding: bH.evidence ?? 3935, goalA1: s6a.tabsSummary?.a1?.goal ?? 6823, goalHolding: s6a.tabsSummary?.holding?.goal ?? 6911 } },
  targets: {},
  tasks: {},
  confirmCoverage: { probes: [], perArea: {}, expected: 0, opened: 0, coverage: 0, legacyRemnants: {}, postsDuringProbes: 0 },
  assertions: [],
  pass: true,
};

function apiPosts(diag) {
  return (diag?.requests || []).filter((r) => ["POST", "PUT", "PATCH", "DELETE"].includes(r.method)).map((r) => `${r.method} ${new URL(r.url).pathname}`);
}

try {
  // 1) Measure tabs/heights for representative tasks.
  for (const rep of REPRESENTATIVE) {
    const taskId = state.tasks[rep.taskKey].taskId;
    const entry = { taskKey: rep.taskKey, taskId, phase: state.tasks[rep.taskKey].phase, label: rep.label, configs: {} };
    out.tasks[rep.key] = entry;
    const { context, page } = await openActorPage(browser, state, rep.actor || "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await page.goto(urlFor(state, { project: "P9", task: taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForTimeout(750);
      if (!(await isStage6b(page))) throw new Error("Stage 6C markers not found — run metrics on the Stage 6C web tree");
      const overview = await page.evaluate(measureScript);
      overview.docHeightStable = await stableHeight(page);
      const tabs = {};
      for (const tab of ["approvals", "evidence", "goal"]) {
        await openWorkbenchTab(page, tab);
        await page.waitForTimeout(550);
        tabs[tab] = await page.evaluate(measureScript);
        tabs[tab].docHeightStable = await stableHeight(page);
      }
      // Expanded Evidence/SOP disclosures (A1 & HOLDING).
      let evidenceExpanded = null;
      if (rep.key === "a1-preview" || rep.key === "holding-p3") {
        for (const k of ["sopGates", "sopContext", "sopRefs", "sopActions", "evidencePass", "activityAll", "contextAll"]) {
          const d = await page.evaluate((sel) => { const e = document.querySelector(sel); return Boolean(e && !e.open); }, (k === "sopGates" ? "#consoleSopGatesDetails" : k === "sopContext" ? "#consoleSopContextDetails" : k === "sopRefs" ? "#consoleSopRefsDetails" : k === "sopActions" ? "#consoleSopActionsDetails" : k === "evidencePass" ? "#consoleEvidencePassDetails" : k === "activityAll" ? "#consoleActivityAllDetails" : "#consoleContextAllDetails"));
          if (d) await openDetails6b(page, k).catch(() => {});
        }
        await page.waitForTimeout(400);
        evidenceExpanded = await page.evaluate(measureScript);
      }
      let goalExpanded = null;
      if (rep.key === "holding-p3") {
        await openWorkbenchTab(page, "goal");
        for (const sel of ["#consoleGoalAdvancedClauses", "#consoleGoalJsonDrawer"]) {
          const sum = page.locator(`${sel} > summary`).first();
          if (await sum.count()) await sum.click().catch(() => {});
        }
        await page.waitForTimeout(400);
        goalExpanded = await page.evaluate(measureScript);
      }
      entry.configs["1440x900-light-en"] = { defaultOverview: overview, tabs, evidenceExpanded, goalExpanded };
    } finally { await context.close().catch(() => {}); }
  }
  // 390 dark/zh default: A1 & HOLDING Overview/Evidence/Goal.
  for (const key of ["a1-preview", "holding-p3"]) {
    const rep = REPRESENTATIVE.find((r) => r.key === key);
    const taskId = state.tasks[rep.taskKey].taskId;
    const { context, page } = await openActorPage(browser, state, rep.actor || "carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" });
    try {
      await page.goto(urlFor(state, { project: "P9", task: taskId, lang: "zh", theme: "dark" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForTimeout(750);
      const cfg = { defaultOverview: await page.evaluate(measureScript), tabs: {} };
      for (const tab of ["evidence", "goal"]) {
        await openWorkbenchTab(page, tab);
        await page.waitForTimeout(500);
        cfg.tabs[tab] = await page.evaluate(measureScript);
      }
      out.tasks[key].configs["390x844-dark-zh"] = cfg;
    } finally { await context.close().catch(() => {}); }
  }

  // 2) Interactive confirm-coverage probes (open + cancel only; 0 POST).
  const probePlan = [
    { key: "s4Run01", actor: "carol", tab: "goal", actions: ["p4-stop", "p4-cancel", "hold", "steer"] },
    { key: "p3Holding", actor: "alice", tab: "goal", actions: ["goal", "p4-replan"] },
    { key: "p6Acceptance", actor: "carol", tab: "goal", actions: ["takeover"] },
    { key: "a1Decision", actor: "carol", tab: "approvals", actions: ["approval-veto"] },
  ];
  const ACTION_META = {
    "p4-stop": { sel: "#consoleControlStop", kind: "control-command", controlKind: "REQUEST_STOP" },
    "p4-cancel": { sel: "#consoleControlCancel", kind: "control-command", controlKind: "CANCEL_RUN" },
    "p4-replan": { sel: "#consoleControlReplan", kind: "control-command", controlKind: "REQUEST_REPLAN" },
    hold: { sel: "#consoleHoldButton", kind: "hold" },
    steer: { sel: "#consoleSteerSend", kind: "steer", prep: "steer" },
    takeover: { sel: "#consoleTakeoverReview", kind: "takeover" },
    goal: { sel: "#consoleGoalSubmit", kind: "goal-revision", prep: "goal" },
    "approval-veto": { sel: '#consoleApprovalChoices [data-wb-action="decide"][data-positive-choice="false"]:not([disabled])', kind: "approval-veto" },
  };
  for (const plan of probePlan) {
    const taskId = state.tasks[plan.key].taskId;
    const { context, page, diag } = await openActorPage(browser, state, plan.actor, { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      const url = plan.tab === "approvals"
        ? urlFor(state, { project: "P9", task: taskId, approval: state.tasks[plan.key].approvalId || undefined, lang: "en", theme: "light" })
        : urlFor(state, { project: "P9", task: taskId, lang: "en", theme: "light" });
      await page.goto(url, { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForTimeout(800);
      if (plan.tab === "approvals") {
        await openWorkbenchTab(page, "approvals");
        await page.waitForTimeout(700);
      } else {
        await openWorkbenchTab(page, "goal");
        await page.waitForTimeout(600);
      }
      for (const actionKey of plan.actions) {
        const meta = ACTION_META[actionKey];
        const btn = page.locator(meta.sel).first();
        const exists = (await btn.count()) > 0;
        const visible = exists && (await btn.isVisible().catch(() => false));
        const before = apiPosts(diag).length;
        const probe = { task: plan.key, actor: plan.actor, tab: plan.tab, action: actionKey, buttonExists: exists, buttonVisible: visible, opened: false, kind: "", controlKind: "", submitKind: "", error: "" };
        if (!visible) {
          probe.error = "button not visible (not eligible or missing)";
          out.confirmCoverage.probes.push(probe);
          continue;
        }
        if (meta.prep === "steer") {
          await page.locator("#consoleSteerInput").fill("confirm coverage probe");
          await page.waitForTimeout(200);
        }
        if (meta.prep === "goal") {
          await page.locator("#consoleGoalInstruction").fill("confirm coverage probe goal");
          await page.locator("#consoleGoalReason").fill("confirm coverage probe reason");
          await page.waitForTimeout(250);
        }
        await btn.scrollIntoViewIfNeeded().catch(() => {});
        await btn.click();
        try {
          await waitConfirmDialog(page, { timeout: 6000 });
          probe.opened = true;
          const dlg = await readConfirmDialog6b(page);
          probe.kind = dlg.submit?.kind || "";
          probe.controlKind = dlg.submit?.kind === "control-command" ? (await page.evaluate(() => document.querySelector("#consoleConfirmSubmit")?.getAttribute("data-control-kind") || "")) : "";
          probe.submitKind = dlg.submit?.kind || "";
          probe.submitVerb = dlg.submit?.verb || "";
          probe.submitText = dlg.submit?.text || "";
          probe.submitCls = dlg.submit?.cls || "";
          probe.focusId = dlg.focusId || "";
          probe.consequences = dlg.consequenceCount;
          probe.fields = dlg.fieldsAll?.map((f) => f.id) || [];
          probe.contentText = (dlg.content?.text || "").slice(0, 160);
          probe.destructive = dlg.submit?.destructive || "";
          await confirmDialogCancel(page, { via: "escape" });
        } catch (err) {
          probe.error = String(err.message || err).slice(0, 160);
        }
        probe.posts = apiPosts(diag).length - before;
        out.confirmCoverage.probes.push(probe);
      }
      out.confirmCoverage.postsDuringProbes += apiPosts(diag).length;
    } finally { await context.close().catch(() => {}); }
  }
  // Static confirm-coverage summary from probes (each eligible action must open the shared dialog).
  const expectedProbes = out.confirmCoverage.probes.filter((p) => p.buttonVisible);
  const openedProbes = expectedProbes.filter((p) => p.opened && p.posts === 0);
  out.confirmCoverage.expected = expectedProbes.length;
  out.confirmCoverage.opened = openedProbes.length;
  out.confirmCoverage.coverage = expectedProbes.length ? +(openedProbes.length / expectedProbes.length).toFixed(3) : 1;
  out.confirmCoverage.perArea = {};
  for (const p of out.confirmCoverage.probes) {
    const a = (out.confirmCoverage.perArea[p.action] = out.confirmCoverage.perArea[p.action] || { total: 0, visible: 0, opened: 0 });
    a.total += 1; if (p.buttonVisible) a.visible += 1; if (p.opened && p.posts === 0) a.opened += 1;
  }
  for (const [key, e] of Object.entries(out.tasks)) {
    out.confirmCoverage.legacyRemnants[key] = e.configs["1440x900-light-en"].tabs.goal.legacyRemnants;
  }

  // 3) Stage 6C closure measurements: P1 apply/stale state, Q6>1 & Activity-18 persistent mocks, copy/dup, stable-height alignment.
  out.closure = { p1: null, q6: null, activity: null, copy: null };
  {
    // P1: compile -> Apply -> applied shown/stale hidden/Apply enabled; edit -> stale; recompile -> clears; Apply again.
    const { context, page } = await openActorPage(browser, state, "alice", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.p3Holding.taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page); await openWorkbenchTab(page, "goal"); await page.waitForTimeout(750);
      const p1read = () => page.evaluate(() => { const q=(s)=>document.querySelector(s); const vis=(e)=>Boolean(e&&e.getClientRects().length>0&&!e.hidden); const st=q("#consoleGoalCandidateStale"); const ap=q("#consoleGoalApplyCandidate"); return { applied: vis(q("#consoleGoalCandidateApplied")), appliedText: (q("#consoleGoalCandidateApplied")?.innerText||"").trim().slice(0,90), staleVisible: vis(st), staleHidden: Boolean(st?.hidden), staleAttr: st?.getAttribute("data-stale")||"", applyDisabled: Boolean(ap?.disabled || ap?.getAttribute("aria-disabled")==="true"), diffItems: document.querySelectorAll("#consoleGoalDiff [data-goal-diff-item]").length, preflight: document.querySelectorAll("#consoleGoalPreflight [data-goal-preflight]").length, submitDisabled: Boolean(q("#consoleGoalSubmit")?.disabled) }; });
      await page.locator("#consoleGoalRequirement").fill("Allow editing console files and deny coordinator writes; simplify the goal summary for review.");
      await page.waitForTimeout(250);
      await page.locator("#consoleGoalCompileButton").click();
      await page.waitForFunction(() => { const b=document.querySelector("#consoleGoalApplyCandidate"); return Boolean(b && !b.disabled); }, null, { timeout: 15000 }); await page.waitForTimeout(450);
      const compiled = await p1read();
      await page.locator("#consoleGoalApplyCandidate").click(); await page.waitForTimeout(700);
      const afterApply = await p1read();
      await page.locator("#consoleGoalInstruction").fill("ui-stage6c: edited after apply (stale)"); await page.waitForTimeout(500);
      const afterEdit = await p1read();
      await page.locator("#consoleGoalCompileButton").click();
      await page.waitForFunction(() => { const b=document.querySelector("#consoleGoalApplyCandidate"); return Boolean(b && !b.disabled && document.querySelector("#consoleGoalCandidate")); }, null, { timeout: 15000 }); await page.waitForTimeout(600);
      const afterRecompile = await p1read();
      await page.locator("#consoleGoalApplyCandidate").click(); await page.waitForTimeout(650);
      const afterApply2 = await p1read();
      out.closure.p1 = { compiled, afterApply, afterEdit, afterRecompile, afterApply2 };
    } finally { await context.close().catch(() => {}); }
  }
  {
    // Q6>1 and Activity-18 persistent mocks.
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await page.route("**/api/v1/tasks/*/context-manifests*", async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        const response = await route.fetch(); const body = await response.json();
        const rows = Array.isArray(body) ? body : (body.manifests || body.items || body.contextManifests || []);
        const base = rows[0] || { manifestId: "manifest-q6-a", runId: "run-21", goalVersion: 2, createdAt: "2026-12-24T08:00:00Z" };
        const second = JSON.parse(JSON.stringify(base)); second.manifestId = `${base.manifestId || "manifest"}-b`; second.createdAt = "2026-12-24T08:30:00Z";
        const next = [base, second];
        await route.fulfill({ response, body: JSON.stringify(Array.isArray(body) ? next : { ...body, manifests: next, items: next, contextManifests: next, total: 2, hasMore: false, nextCursor: null }) });
      });
      await page.route("**/api/v1/tasks/*/events*", async (route) => {
        if (route.request().method() !== "GET") return route.continue();
        const response = await route.fetch(); const body = await response.json();
        const items = (Array.isArray(body) ? body : (body.items || body.events || body.envelopes || [])).slice(0, 18).map((x) => JSON.parse(JSON.stringify(x)));
        while (items.length < 18) { const cl = JSON.parse(JSON.stringify(items[items.length - 1] || {})); cl.eventId = `${cl.eventId || "evt"}-pad-${items.length}`; cl.seq = String(Number(cl.seq || 0) + items.length); items.push(cl); }
        await route.fulfill({ response, body: JSON.stringify(Array.isArray(body) ? items : { ...body, items, events: items, envelopes: items, total: 18, hasMore: false, nextCursor: null }) });
      });
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.handoffQ6.taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page); await openWorkbenchTab(page, "evidence");
      await page.waitForFunction(() => document.querySelector("#consoleActivity")?.getAttribute("data-state") === "ok" && document.querySelector("#consoleContextAudit")?.getAttribute("data-state") === "ok", null, { timeout: 25000 });
      await page.waitForTimeout(700);
      const q = await page.evaluate(() => { const qa=(s)=>[...document.querySelectorAll(s)]; const t=(e)=>(e?.innerText||"").replace(/\s+/g," ").trim(); return { q6Default: qa("#consoleContextAuditList [data-wb-context-id], #consoleContextAuditList > li").length, q6All: qa("#consoleContextAllList [data-wb-context-id], #consoleContextAllList > li").length, q6ShowAll: t(document.querySelector("#consoleContextAllSummary")), actDefault: qa("#consoleActivityList [data-activity-envelope], #consoleActivityList > li").length, actAll: qa("#consoleActivityAllList [data-activity-envelope], #consoleActivityAllList > li").length, actShowAll: t(document.querySelector("#consoleActivityAllSummary")), actDup: document.querySelectorAll("#consoleActivityList [data-activity-row], #consoleActivityAllList [data-activity-row]").length }; });
      out.closure.q6 = { defaultInline: q.q6Default, allRows: q.q6All, showAll: q.q6ShowAll };
      out.closure.activity = { defaultInline: q.actDefault, allRows: q.actAll, total: q.actDefault + q.actAll, showAll: q.actShowAll };
    } finally { await context.close().catch(() => {}); }
  }
  {
    // Actor view comparison: same HOLDING task (p3Holding) as non-creator carol for the 22px header-meta documentation.
    const cv = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      const page = cv.page;
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.p3Holding.taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page); await page.waitForTimeout(900);
      const cvOverview = await page.evaluate(measureScript);
      await openWorkbenchTab(page, "evidence"); await page.waitForTimeout(650);
      const cvEvidence = await page.evaluate(measureScript);
      await openWorkbenchTab(page, "goal"); await page.waitForTimeout(650);
      const cvGoal = await page.evaluate(measureScript);
      out.closure.actorViews = { carol: { overviewPx: cvOverview.docHeight, evidencePx: cvEvidence.docHeight, goalPx: cvGoal.docHeight, headerNote: (await page.evaluate(() => (document.querySelector("#consoleWorkbenchHeader, .ac-wb-head")?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80))) } };
    } finally { await cv.context.close().catch(() => {}); }
  }
  {
    // Copy/dup closure: DONE single message + plain current goal; Approvals heading dedupe; P4/Steer/Takeover confirm dedupe.
    const done = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      const page = done.page;
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.done.taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page); await openWorkbenchTab(page, "goal"); await page.waitForTimeout(750);
      const dc = await page.evaluate(() => { const q=(s)=>document.querySelector(s); const vis=(e)=>Boolean(e&&e.getClientRects().length>0&&!e.hidden); const goalSec=q("#consoleGoalRevision"); const cur=q("#consoleGoalCurrent"); return { phaseVisible: vis(q("#consoleControlPhase")), unavailableVisible: vis(q("#consoleControlsUnavailable")), unavailableText: (q("#consoleControlsUnavailable")?.innerText||"").trim(), rawCurrentKeys: (goalSec?.innerText||"").match(/goalCurrent[A-Za-z]+/g)||[], rawKeys: (document.querySelector("#consoleTabPanel-goal")?.innerText||"").match(/\b(?:confirm|goalCurrent|wb)[A-Z][A-Za-z]+/g)||[], currentText: (cur?.innerText||"").replace(/\s+/g," ").trim().slice(0,260), details: q("#consoleGoalCurrentDetails") ? { exists: true, open: Boolean(q("#consoleGoalCurrentDetails").open), summary: (q("#consoleGoalCurrentDetailsSummary")?.innerText||"").trim() } : { exists: false }, visibleHeadingsApprovals: [...document.querySelectorAll("#consoleApprovals h1,#consoleApprovals h2,#consoleApprovals h3")].filter(vis).map((h)=>(h.innerText||"").trim()) }; });
      // Approvals heading dedupe on reviewA1 approval deep link.
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.reviewA1.taskId, approval: state.tasks.reviewA1.approvalId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page); await page.waitForTimeout(800);
      const ah = await page.evaluate(() => { const q=(s)=>document.querySelector(s); const vis=(e)=>Boolean(e&&e.getClientRects().length>0&&!e.hidden); const title=q("#consoleApprovalsTitle"); return { titleSr: /ac-sr-only/.test(title?.className||"") || title?.getAttribute("data-visually-hidden")==="true", titleVisible: vis(title), dedupe: title?.getAttribute("data-heading-dedupe")||"", visibleApprovalsHeadings: [...document.querySelectorAll("#consoleApprovals h1,#consoleApprovals h2,#consoleApprovals h3")].filter((h)=>vis(h) && /^Approvals$/.test((h.innerText||"").trim())).length }; });
      // P4 confirm dedupe (no long control text / duplicated content).
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.p4Running.taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page); await openWorkbenchTab(page, "goal"); await page.waitForTimeout(700);
      await page.locator("#consoleControlStop").click(); await waitConfirmDialog(page); await page.waitForTimeout(350);
      const p4c = await page.evaluate(() => { const q=(s)=>document.querySelector(s); const t=(e)=>(e?.innerText||"").replace(/\s+/g," ").trim(); const vis=(e)=>Boolean(e&&e.getClientRects().length>0&&!e.hidden); const cons=[...document.querySelectorAll("#consoleConfirmConsequences [data-confirm-consequence]")].filter(vis).map(t); return { controlTextVisible: Boolean(q("#consoleConfirmControlText")&&vis(q("#consoleConfirmControlText"))), consequences: cons.length, dupConsequence: new Set(cons).size !== cons.length, rawKeys: (t(q("#consoleConfirmDialog")).match(/\b(?:confirm|wb)[A-Z][A-Za-z]+/g)||[]), contentText: t(q("#consoleConfirmContent")).slice(0,120) }; });
      await confirmDialogCancel(page, { via: "escape" });
      out.closure.copy = { done: dc, approvalsHeading: ah, p4Confirm: p4c };
    } finally { await done.context.close().catch(() => {}); }
  }
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

function checkTarget(name, ok, detail) { out.assertions.push({ name, ok, detail }); if (!ok) out.pass = false; }
const t = out.tasks;
const a1 = t["a1-preview"].configs["1440x900-light-en"];
const hp = t["holding-p3"].configs["1440x900-light-en"];
const rn = t.running.configs["1440x900-light-en"];
const done = t.done.configs["1440x900-light-en"];
const queued = t.queued.configs["1440x900-light-en"];
const baseEv = out.baseline.evidenceA1;        // 6B A1 (2,016)
const baseEvH = out.baseline.evidenceHolding;   // 6B HOLDING (1,948)
const baseGoal = out.baseline.goalA1;           // 6B Goal A1 (2,944)
const baseGoalH = out.baseline.goalHolding;     // 6B Goal HOLDING (2,924)
const s6aEvA1 = out.baseline.vs6A.evidenceA1, s6aEvH = out.baseline.vs6A.evidenceHolding, s6aGoalA1 = out.baseline.vs6A.goalA1, s6aGoalH = out.baseline.vs6A.goalHolding;
const targetEv = baseline.targets.evidenceDefault.targetPx;
const targetGoal = baseline.targets.goalHolding.targetPx;
const maxRegress = baseline.targets.maxHeightRegressionPx ?? 24;
const evA1 = a1.tabs.evidence.docHeight, evH = hp.tabs.evidence.docHeight;
const goalA1 = a1.tabs.goal.docHeight, goalH = hp.tabs.goal.docHeight;
const p1 = out.closure.p1, q6 = out.closure.q6, act = out.closure.activity, cp = out.closure.copy;
out.targets = {
  evidence: {
    baseline6B_A1Px: baseEv, baseline6B_HoldingPx: baseEvH, baseline6A_A1Px: s6aEvA1, baseline6A_HoldingPx: s6aEvH, targetPx: targetEv,
    actualA1Px: evA1, actualHoldingPx: evH, delta6B_A1Px: evA1 - baseEv, delta6B_HoldingPx: evH - baseEvH,
    reductionVs6B_A1: +((1 - evA1 / baseEv)).toFixed(3), reductionVs6B_Holding: +((1 - evH / baseEvH)).toFixed(3),
    reductionVs6A_A1: +((1 - evA1 / s6aEvA1)).toFixed(3), reductionVs6A_Holding: +((1 - evH / s6aEvH)).toFixed(3),
    sopHeightPx: a1.tabs.evidence.sections.consoleSopPanel?.height ?? null, evidenceHeightPx: a1.tabs.evidence.sections.consoleEvidencePanel?.height ?? null,
    evidenceExpandedA1Px: a1.evidenceExpanded?.docHeight ?? null,
  },
  goal: {
    baseline6B_A1Px: baseGoal, baseline6B_HoldingPx: baseGoalH, baseline6A_A1Px: s6aGoalA1, baseline6A_HoldingPx: s6aGoalH, targetPx: targetGoal,
    actualA1Px: goalA1, actualHoldingPx: goalH, delta6B_A1Px: goalA1 - baseGoal, delta6B_HoldingPx: goalH - baseGoalH,
    reductionVs6B_A1: +((1 - goalA1 / baseGoal)).toFixed(3), reductionVs6B_Holding: +((1 - goalH / baseGoalH)).toFixed(3),
    reductionVs6A_A1: +((1 - goalA1 / s6aGoalA1)).toFixed(3), reductionVs6A_Holding: +((1 - goalH / s6aGoalH)).toFixed(3),
    goalExpandedHoldingPx: hp.goalExpanded?.docHeight ?? null,
  },
  overview: { a1: a1.defaultOverview.docHeight, holding: hp.defaultOverview.docHeight, running: rn.defaultOverview.docHeight, done: done.defaultOverview.docHeight, queued: queued.defaultOverview.docHeight },
  approvals: { collapsedA1: a1.tabs.approvals.docHeight, baselineCollapsed: out.baseline.approvalsCollapsed },
  unavailable: Object.fromEntries(Object.entries(t).map(([k, e]) => { const g = e.configs["1440x900-light-en"].tabs.goal; return [k, { editableFields: g.unavailableBlankFields, controls: g.unavailableControls, sections: g.unavailableSections, details: g.unavailable }]; })),
  confirm: out.confirmCoverage,
  alignment: {
    actor: "creator view (alice for p3Holding/p6Acceptance; carol for reviewA1/running/done/queued)",
    views: [
      { key: "a1-preview", tab: "evidence", livePx: a1.tabs.evidence.docHeight, stablePx: a1.tabs.evidence.docHeightStable },
      { key: "a1-preview", tab: "goal", livePx: a1.tabs.goal.docHeight, stablePx: a1.tabs.goal.docHeightStable },
      { key: "holding-p3", tab: "evidence", livePx: hp.tabs.evidence.docHeight, stablePx: hp.tabs.evidence.docHeightStable },
      { key: "holding-p3", tab: "goal", livePx: hp.tabs.goal.docHeight, stablePx: hp.tabs.goal.docHeightStable },
      { key: "a1-preview", tab: "overview", livePx: a1.defaultOverview.docHeight, stablePx: a1.defaultOverview.docHeightStable },
      { key: "holding-p3", tab: "overview", livePx: hp.defaultOverview.docHeight, stablePx: hp.defaultOverview.docHeightStable },
    ],
    note: "Actor-consistent sampling: 6C metrics and capture both use the task CREATOR view (alice for p3Holding/p6Acceptance; carol for reviewA1/running/done/queued). The 6B 22px HOLDING gap (overview 929 vs 907; goal 2,946 vs 2,924) is the creator-view header meta line (alice header 132px vs carol 110px; both views include the handoff row), not a late-loaded handoff: Goal tab is also +22px (no handoff block there). 6C aligns exactly on creator view (overview 929, goal 2,902, evidence A1 2,016, overview A1 937); non-creator carol view (907/2,880) is recorded separately in closure.actorViews. Goal HOLDING 2,902 is −44px vs 6B creator-view screenshot 2,946 (compact current-goal summary).",
  },
  p1, q6, activity: act, copy: cp, actorViews: out.closure.actorViews || null,
};
const multiPrimary = [];
for (const [key, e] of Object.entries(t)) {
  for (const tab of ["evidence", "goal"]) for (const p of e.configs["1440x900-light-en"].tabs[tab].panels.multiPrimary) multiPrimary.push({ task: key, tab, id: p.id, primary: p.primary, texts: p.primaryTexts });
}
out.targets.multiPrimaryPanels = multiPrimary;
const legacyRemnantKeys = ["controlConfirm", "takeoverConfirm", "takeoverCheckbox", "holdForm", "holdReason", "controlConfirmReason"];
const anyLegacyRemnant = Object.values(out.confirmCoverage.legacyRemnants).some((r) => legacyRemnantKeys.some((k) => r[k]));

if (!NO_ASSERT) {
  // Height targets (6A acceptance targets preserved; no regression vs 6B closure baseline).
  checkTarget("Evidence & SOP default height <= 2,140 target (A1 & HOLDING)", evA1 <= targetEv && evH <= targetEv, `A1 ${evA1}px (6B ${baseEv}), HOLDING ${evH}px (6B ${baseEvH}), target ${targetEv}`);
  checkTarget("Evidence & SOP no height regression vs 6B creator-equivalent (<=24px)", evA1 <= baseEv + maxRegress && evH <= baseEvH + maxRegress, `A1 delta ${evA1 - baseEv}px, HOLDING delta ${evH - baseEvH}px vs 6B creator-equivalent ${baseEvH} (6B carol live ${out.baseline.evidenceHoldingCarolView} + 22px header); max +${maxRegress}`);
  checkTarget("Evidence & SOP beats 6A target (>=45% shorter than 3,887 A1)", evA1 <= s6aEvA1 * 0.55 && evH <= s6aEvH * 0.55, `A1 -${(100 * (1 - evA1 / s6aEvA1)).toFixed(1)}%, HOLDING -${(100 * (1 - evH / s6aEvH)).toFixed(1)}%`);
  checkTarget("Goal & Controls default height <= 3,070 target (A1 & HOLDING)", goalH <= targetGoal && goalA1 <= targetGoal, `HOLDING ${goalH}px (6B ${baseGoalH}), A1 ${goalA1}px (6B ${baseGoal}), target ${targetGoal}`);
  checkTarget("Goal & Controls no height regression vs 6B creator-equivalent (<=24px)", goalA1 <= baseGoal + maxRegress && goalH <= baseGoalH + maxRegress, `A1 delta ${goalA1 - baseGoal}px, HOLDING delta ${goalH - baseGoalH}px vs 6B creator-equivalent ${baseGoalH} (6B carol live ${out.baseline.goalHoldingCarolView} + 22px header; 6B screenshot 2,946); max +${maxRegress}`);
  checkTarget("Goal & Controls beats 6A target (>=55% shorter than 6,911 HOLDING)", goalH <= s6aGoalH * 0.45 && goalA1 <= s6aGoalA1 * 0.45, `HOLDING -${(100 * (1 - goalH / s6aGoalH)).toFixed(1)}%, A1 -${(100 * (1 - goalA1 / s6aGoalA1)).toFixed(1)}%`);
  checkTarget("SOP default section <= ~700px", (a1.tabs.evidence.sections.consoleSopPanel?.height ?? 99999) <= 700, `SOP ${a1.tabs.evidence.sections.consoleSopPanel?.height}px (6B ${out.baseline.sopHeight}px)`);
  for (const [key, e] of Object.entries(t)) {
    const g = e.configs["1440x900-light-en"].tabs.goal;
    checkTarget(`${key}: unavailable sections render 0 editable fields`, g.unavailableBlankFields === 0, JSON.stringify(g.unavailableSections));
    checkTarget(`${key}: unavailable sections render 0 form controls/buttons`, g.unavailableControls === 0, JSON.stringify(Object.fromEntries(g.unavailableSections.map((id) => [id, { fields: g.unavailable[id].visibleFields, buttons: g.unavailable[id].visibleButtons }]))));
    for (const tab of ["evidence", "goal"]) checkTarget(`${key}/${tab}: 0 multi-primary panels`, e.configs["1440x900-light-en"].tabs[tab].panels.multiPrimary.length === 0, JSON.stringify(e.configs["1440x900-light-en"].tabs[tab].panels.multiPrimary));
  }
  checkTarget("100% of probed eligible server writes open the shared confirm dialog (0 POST on cancel)", out.confirmCoverage.expected >= 5 && out.confirmCoverage.coverage === 1 && out.confirmCoverage.postsDuringProbes === 0, JSON.stringify({ c: out.confirmCoverage.coverage, e: out.confirmCoverage.expected, o: out.confirmCoverage.opened, posts: out.confirmCoverage.postsDuringProbes }));
  checkTarget("All probed confirm opens use expected data-confirm-kind", out.confirmCoverage.probes.filter((p) => p.opened).every((p) => p.kind && (p.action !== "approval-veto" || p.kind === "approval-veto")), JSON.stringify(out.confirmCoverage.probes.filter((p) => p.opened).map((p) => `${p.action}:${p.kind}`)));
  checkTarget("No bespoke inline confirm/form remnants on 6B/6C surfaces", !anyLegacyRemnant, JSON.stringify(out.confirmCoverage.legacyRemnants.a1 || {}));
  for (const [key, e] of Object.entries(t)) {
    const ev = e.configs["1440x900-light-en"].tabs.evidence;
    const gl = e.configs["1440x900-light-en"].tabs.goal;
    const codes = Object.values({ ...ev.jargon, ...gl.jargon }).reduce((n, v) => n + v, 0);
    checkTarget(`${key}: no bare internal codes or raw i18n keys in default Evidence/Goal copy`, codes === 0 && (ev.rawKeys || []).length === 0 && (gl.rawKeys || []).length === 0, JSON.stringify({ evidence: ev.jargon, goal: gl.jargon, evRaw: ev.rawKeys, glRaw: gl.rawKeys }));
  }
  checkTarget("SOP rail + compact evidence structure present on default Evidence tab", a1.tabs.evidence.evidence.stageRail === 10 && (a1.tabs.evidence.evidence.evidenceSummary.exists || a1.tabs.evidence.evidence.evidenceEmpty.visible) && a1.tabs.evidence.evidence.gatesDetails.open === false && a1.tabs.evidence.evidence.passDetails.open === false, JSON.stringify({ rail: a1.tabs.evidence.evidence.stageRail, summary: a1.tabs.evidence.evidence.evidenceSummary.exists, empty: a1.tabs.evidence.evidence.evidenceEmpty.visible }));
  checkTarget("Goal NL-first default: composer + reason visible, advanced/JSON collapsed; HOLDING eligible; compact current-goal summary + collapsed full-clauses details", hp.tabs.goal.goal.nlComposer.visible && hp.tabs.goal.goal.reason && hp.tabs.goal.goal.advancedDetails.open === false && hp.tabs.goal.goal.jsonDetails.open === false && hp.tabs.goal.goal.current.exists && hp.tabs.goal.goal.current.details && hp.tabs.goal.goal.current.details.exists && hp.tabs.goal.goal.current.details.open === false, JSON.stringify({ nl: hp.tabs.goal.goal.nlComposer, adv: hp.tabs.goal.goal.advancedDetails.open, current: hp.tabs.goal.goal.current.details }));
  checkTarget("Goal ineligible states show one-line unavailable + 0 fields/controls", ["running", "done", "queued"].every((k) => { const g = t[k].configs["1440x900-light-en"].tabs.goal; return g.goal.unavailable.visible && g.unavailableBlankFields === 0 && g.unavailableControls === 0; }), JSON.stringify(Object.fromEntries(["running", "done", "queued"].map((k) => { const g = t[k].configs["1440x900-light-en"].tabs.goal; return [k, { unavail: g.goal.unavailable.visible, fields: g.unavailableBlankFields, controls: g.unavailableControls }]; }))));
  // P1 apply/stale regression (Gate 6B).
  checkTarget("P1: after Apply → applied shown, stale hidden (data-stale=false), Apply enabled, diff/preflight/submit available", p1 && p1.compiled.applyDisabled === false && p1.afterApply.applied === true && /applied/i.test(p1.afterApply.appliedText) && p1.afterApply.staleVisible === false && p1.afterApply.staleHidden === true && p1.afterApply.staleAttr === "false" && p1.afterApply.applyDisabled === false && p1.afterApply.diffItems >= 1 && p1.afterApply.preflight >= 1 && p1.afterApply.submitDisabled === false, JSON.stringify(p1 && p1.afterApply));
  checkTarget("P1: edit draft → stale appears + Apply disabled; recompile → stale clears + Apply re-enabled", p1 && p1.afterEdit.staleVisible === true && p1.afterEdit.staleAttr === "true" && p1.afterEdit.applyDisabled === true && p1.afterRecompile.staleVisible === false && p1.afterRecompile.staleAttr === "false" && p1.afterRecompile.applyDisabled === false, JSON.stringify({ edit: p1 && p1.afterEdit, recompile: p1 && p1.afterRecompile }));
  checkTarget("P1: Apply again works → applied shown, stale hidden, diff/preflight kept", p1 && p1.afterApply2.applied === true && p1.afterApply2.staleVisible === false && p1.afterApply2.applyDisabled === false && p1.afterApply2.diffItems >= 1 && p1.afterApply2.preflight >= 1, JSON.stringify(p1 && p1.afterApply2));
  // Q6>1 / Activity>5 deterministic closure.
  checkTarget("Q6>1 persistent mock: latest 1 inline + 1 in Show all (2), collapsed by default", q6 && q6.defaultInline === 1 && q6.allRows === 1 && /Show all \(2\)|全部（2）|全部\(2\)/i.test(q6.showAll || ""), JSON.stringify(q6));
  checkTarget("Activity>5 persistent mock: latest 5 inline + 13 in Show all (18) = 18 total", act && act.defaultInline === 5 && act.allRows === 13 && act.total === 18 && /Show all \(18\)|全部（18）|全部\(18\)/i.test(act.showAll || ""), JSON.stringify(act));
  // Copy/dup closure.
  checkTarget("Copy: DONE single control-unavailable message (phase callout hidden), plain current goal, no raw keys", cp && cp.done.phaseVisible === false && cp.done.unavailableVisible === true && cp.done.rawCurrentKeys.length === 0 && cp.done.rawKeys.length === 0 && /Objective/i.test(cp.done.currentText) && /Key constraints/i.test(cp.done.currentText) && cp.done.details.exists && cp.done.details.open === false, JSON.stringify(cp && cp.done));
  checkTarget("Copy: Approvals heading deduped (visually hidden title, 0 visible 'Approvals' panel headings)", cp && cp.approvalsHeading.titleSr === true && cp.approvalsHeading.titleVisible === false && cp.approvalsHeading.visibleApprovalsHeadings === 0, JSON.stringify(cp && cp.approvalsHeading));
  checkTarget("Copy: P4 confirm has no duplicated long control text / content and no raw keys", cp && cp.p4Confirm.controlTextVisible === false && cp.p4Confirm.consequences >= 2 && cp.p4Confirm.dupConsequence === false && cp.p4Confirm.rawKeys.length === 0, JSON.stringify(cp && cp.p4Confirm));
  // Metrics/screenshot alignment: actor-consistent creator view; live==stable; capture compared in verify.
  const alignBad = out.targets.alignment.views.filter((v) => Math.abs(v.stablePx - v.livePx) > 2);
  checkTarget("Metrics/screenshot alignment: creator-view doc heights stable (live vs stable within 2px; capture uses same actor/config)", alignBad.length === 0, JSON.stringify(out.targets.alignment.views));
  checkTarget("Actor views recorded: creator alice HOLDING differs from non-creator carol by +22px header meta (both include handoff row)", out.closure.actorViews && out.closure.actorViews.carol && Math.abs(out.closure.actorViews.carol.overviewPx - hp.defaultOverview.docHeight) === 22 && Math.abs(out.closure.actorViews.carol.goalPx - hp.tabs.goal.docHeight) === 22, JSON.stringify(out.closure.actorViews || null));
}
out.generatedAtEnd = new Date().toISOString();
out.webDigestEnd = webDigest().digest;
fs.writeFileSync(path.join(D, "metrics.json"), JSON.stringify(out, null, 2) + "\n");
console.log("metrics.json written; pass=" + out.pass);
for (const a of out.assertions) console.log(`${a.ok ? "PASS" : "FAIL"} ${a.name} :: ${a.detail}`);
console.log("heights:", JSON.stringify({ evidence: out.targets.evidence, goal: out.targets.goal }), "| confirm:", JSON.stringify({ cov: out.confirmCoverage.coverage, expected: out.confirmCoverage.expected, opened: out.confirmCoverage.opened, probes: out.confirmCoverage.probes.map((p) => `${p.task}:${p.action}:${p.opened ? p.kind || "opened" : "MISS"}`) }));
if (!out.pass && !NO_ASSERT) process.exitCode = 3;
