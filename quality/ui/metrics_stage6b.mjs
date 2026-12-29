#!/usr/bin/env node
/*
 * Stage 6B metrics: simplified Evidence/SOP + Goal/Controls, unavailable
 * one-liners, shared-confirm coverage and primary counts, compared against the
 * frozen Stage 6A evidence (evidence/ui/stage6a/metrics.json).
 *
 * Read-only to the app (confirm dialogs are opened then cancelled; no POST).
 * Writes .artifacts/ui/stage6b/metrics.json.
 * Usage: node quality/ui/metrics_stage6b.mjs [--no-assert]
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { REPO_ROOT, launchBrowser, openActorPage, startFixture, urlFor } from "./lib/harness.mjs";
import { openWorkbenchTab, waitWorkbenchReady } from "./lib/stage6a_nav.mjs";
import { isStage6b, readUnavailableSections, waitConfirmDialog, readConfirmDialog6b, confirmDialogCancel, openDetails6b } from "./lib/stage6b_nav.mjs";

const D = path.join(REPO_ROOT, ".artifacts/ui/stage6b");
fs.mkdirSync(D, { recursive: true });
const S6A_METRICS = path.join(HISTORY_UI, "stage6a/metrics.json");
const BASELINE_JSON = path.join(REPO_ROOT, "quality/ui/test_baseline_stage6b.json");
const NO_ASSERT = process.argv.includes("--no-assert");
const s6a = JSON.parse(fs.readFileSync(S6A_METRICS, "utf8"));
const baseline = JSON.parse(fs.readFileSync(BASELINE_JSON, "utf8"));
const bA = s6a.tabsSummary?.a1 || {};
const bH = s6a.tabsSummary?.holding || {};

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
    current: (() => { const el = q("#consoleGoalCurrent"); return el ? { exists: true, visible: vis(el), text: txt(el).slice(0, 160) } : { exists: false }; })(),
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
  task: "task-160 (Stage 6B metrics vs frozen Stage 6A evidence task-157/156)",
  generatedAt: new Date().toISOString(),
  web,
  baseline: { source: "docs/planning/AgentConsistency-1.0/evidence/ui/stage6a/metrics.json", webDigest: s6a.web?.digest || null, evidenceA1: bA.evidence ?? null, evidenceHolding: bH.evidence ?? null, goalA1: bA.goal ?? null, goalHolding: bH.goal ?? null, approvalsCollapsed: bA.approvalsCollapsed ?? null, approvalsExpanded: bA.approvalsExpanded ?? null, goalTabUnavailable: s6a.goalTabUnavailable || null },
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
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await page.goto(urlFor(state, { project: "P9", task: taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await waitWorkbenchReady(page);
      await page.waitForTimeout(750);
      if (!(await isStage6b(page))) throw new Error("Stage 6B markers not found — run metrics on the Stage 6B web tree");
      const overview = await page.evaluate(measureScript);
      const tabs = {};
      for (const tab of ["approvals", "evidence", "goal"]) {
        await openWorkbenchTab(page, tab);
        await page.waitForTimeout(550);
        tabs[tab] = await page.evaluate(measureScript);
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
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" });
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
const baseEv = out.baseline.evidenceA1;
const baseEvH = out.baseline.evidenceHolding;
const baseGoal = out.baseline.goalA1;
const baseGoalH = out.baseline.goalHolding;
const targetEv = baseline.targets.evidenceDefault.targetPx;
const targetGoal = baseline.targets.goalHolding.targetPx;
const evA1 = a1.tabs.evidence.docHeight, evH = hp.tabs.evidence.docHeight;
const goalA1 = a1.tabs.goal.docHeight, goalH = hp.tabs.goal.docHeight;
out.targets = {
  evidence: { baselineA1Px: baseEv, baselineHoldingPx: baseEvH, targetPx: targetEv, actualA1Px: evA1, actualHoldingPx: evH, reductionA1: +((1 - evA1 / baseEv)).toFixed(3), reductionHolding: +((1 - evH / baseEvH)).toFixed(3), sopHeightPx: a1.tabs.evidence.sections.consoleSopPanel?.height ?? null, evidenceHeightPx: a1.tabs.evidence.sections.consoleEvidencePanel?.height ?? null, evidenceExpandedA1Px: a1.evidenceExpanded?.docHeight ?? null },
  goal: { baselineA1Px: baseGoal, baselineHoldingPx: baseGoalH, targetPx: targetGoal, actualA1Px: goalA1, actualHoldingPx: goalH, reductionA1: +((1 - goalA1 / baseGoal)).toFixed(3), reductionHolding: +((1 - goalH / baseGoalH)).toFixed(3), goalExpandedHoldingPx: hp.goalExpanded?.docHeight ?? null },
  overview: { a1: a1.defaultOverview.docHeight, holding: hp.defaultOverview.docHeight, running: rn.defaultOverview.docHeight, done: done.defaultOverview.docHeight, queued: queued.defaultOverview.docHeight },
  approvals: { collapsedA1: a1.tabs.approvals.docHeight, baselineCollapsed: out.baseline.approvalsCollapsed },
  unavailable: Object.fromEntries(Object.entries(t).map(([k, e]) => { const g = e.configs["1440x900-light-en"].tabs.goal; return [k, { editableFields: g.unavailableBlankFields, controls: g.unavailableControls, sections: g.unavailableSections, details: g.unavailable }]; })),
  confirm: out.confirmCoverage,
};
const multiPrimary = [];
for (const [key, e] of Object.entries(t)) {
  for (const tab of ["evidence", "goal"]) for (const p of e.configs["1440x900-light-en"].tabs[tab].panels.multiPrimary) multiPrimary.push({ task: key, tab, id: p.id, primary: p.primary, texts: p.primaryTexts });
}
out.targets.multiPrimaryPanels = multiPrimary;
const legacyRemnantKeys = ["controlConfirm", "takeoverConfirm", "takeoverCheckbox", "holdForm", "holdReason", "controlConfirmReason"];
const anyLegacyRemnant = Object.values(out.confirmCoverage.legacyRemnants).some((r) => legacyRemnantKeys.some((k) => r[k]));

if (!NO_ASSERT) {
  checkTarget("Evidence & SOP default height <= target (>=45% shorter than 6A)", evA1 <= targetEv && evH <= targetEv, `A1 ${evA1}px (${(100 * evA1 / baseEv).toFixed(1)}% of 6A ${baseEv}), HOLDING ${evH}px (vs 6A ${baseEvH}); target <=${targetEv}px`);
  checkTarget("Evidence & SOP reaches >=45% reduction vs 6A", evA1 <= baseEv * 0.55 && evH <= baseEvH * 0.55, `A1 -${(100 * (1 - evA1 / baseEv)).toFixed(1)}%, HOLDING -${(100 * (1 - evH / baseEvH)).toFixed(1)}%`);
  checkTarget("Goal & Controls HOLDING default height <= target (>=55% shorter than 6A)", goalH <= targetGoal && goalA1 <= targetGoal, `HOLDING ${goalH}px (${(100 * goalH / baseGoalH).toFixed(1)}% of 6A ${baseGoalH}), A1 ${goalA1}px (vs 6A ${baseGoal}); target <=${targetGoal}px`);
  checkTarget("Goal & Controls reaches >=55% reduction vs 6A", goalH <= baseGoalH * 0.45 && goalA1 <= baseGoal * 0.45, `HOLDING -${(100 * (1 - goalH / baseGoalH)).toFixed(1)}%, A1 -${(100 * (1 - goalA1 / baseGoal)).toFixed(1)}%`);
  checkTarget("SOP default section <= ~700px", (a1.tabs.evidence.sections.consoleSopPanel?.height ?? 99999) <= 700, `SOP ${a1.tabs.evidence.sections.consoleSopPanel?.height}px (target <=700)`);
  for (const [key, e] of Object.entries(t)) {
    const g = e.configs["1440x900-light-en"].tabs.goal;
    checkTarget(`${key}: unavailable sections render 0 editable fields`, g.unavailableBlankFields === 0, JSON.stringify(g.unavailableSections));
    checkTarget(`${key}: unavailable sections render 0 form controls/buttons`, g.unavailableControls === 0, JSON.stringify(Object.fromEntries(g.unavailableSections.map((id) => [id, { fields: g.unavailable[id].visibleFields, buttons: g.unavailable[id].visibleButtons }]))));
    for (const tab of ["evidence", "goal"]) checkTarget(`${key}/${tab}: 0 multi-primary panels`, e.configs["1440x900-light-en"].tabs[tab].panels.multiPrimary.length === 0, JSON.stringify(e.configs["1440x900-light-en"].tabs[tab].panels.multiPrimary.map((p) => p.id)));
  }
  checkTarget("100% of probed eligible server writes open the shared confirm dialog (0 POST on cancel)", out.confirmCoverage.expected >= 5 && out.confirmCoverage.coverage === 1 && out.confirmCoverage.postsDuringProbes === 0, JSON.stringify({ expected: out.confirmCoverage.expected, opened: out.confirmCoverage.opened, posts: out.confirmCoverage.postsDuringProbes, perArea: out.confirmCoverage.perArea }));
  checkTarget("All probed confirm opens use expected data-confirm-kind", out.confirmCoverage.probes.filter((p) => p.opened).every((p) => p.kind && (p.action !== "approval-veto" || p.kind === "approval-veto")), JSON.stringify(out.confirmCoverage.probes.filter((p) => p.opened).map((p) => ({ a: p.action, k: p.kind, c: p.controlKind }))));
  checkTarget("No bespoke inline confirm/form remnants on 6B surfaces", !anyLegacyRemnant, JSON.stringify(out.confirmCoverage.legacyRemnants.a1 || {}));
  for (const [key, e] of Object.entries(t)) {
    const ev = e.configs["1440x900-light-en"].tabs.evidence;
    const gl = e.configs["1440x900-light-en"].tabs.goal;
    const codes = Object.values({ ...ev.jargon, ...gl.jargon }).reduce((n, v) => n + v, 0);
    checkTarget(`${key}: no bare internal codes in default Evidence/Goal copy`, codes === 0, JSON.stringify({ evidence: ev.jargon, goal: gl.jargon }));
  }
  // reviewA1 (A1) has no evidence bundle yet (empty state); DONE covers the evidence summary/PASS disclosure.
  // The compact default structure is: 10-stage rail + (summary bar OR honest empty state) + collapsed gates/PASS.
  checkTarget("SOP rail + compact evidence structure present on default Evidence tab", a1.tabs.evidence.evidence.stageRail === 10 && (a1.tabs.evidence.evidence.evidenceSummary.exists || a1.tabs.evidence.evidence.evidenceEmpty.visible) && a1.tabs.evidence.evidence.gatesDetails.open === false && a1.tabs.evidence.evidence.passDetails.open === false, JSON.stringify({ rail: a1.tabs.evidence.evidence.stageRail, summary: a1.tabs.evidence.evidence.evidenceSummary.exists, empty: a1.tabs.evidence.evidence.evidenceEmpty.visible, gatesOpen: a1.tabs.evidence.evidence.gatesDetails.open, passOpen: a1.tabs.evidence.evidence.passDetails.open }));
  checkTarget("Goal NL-first default: composer + reason visible, advanced/JSON collapsed; HOLDING eligible", hp.tabs.goal.goal.nlComposer.visible && hp.tabs.goal.goal.reason && hp.tabs.goal.goal.advancedDetails.open === false && hp.tabs.goal.goal.jsonDetails.open === false && !hp.tabs.goal.goal.unavailable.visible, JSON.stringify({ nl: hp.tabs.goal.goal.nlComposer, reason: hp.tabs.goal.goal.reason, advOpen: hp.tabs.goal.goal.advancedDetails.open, jsonOpen: hp.tabs.goal.goal.jsonDetails.open, unavail: hp.tabs.goal.goal.unavailable }));
  checkTarget("Goal ineligible states show one-line unavailable + 0 fields/controls", ["running", "done", "queued"].every((k) => { const g = t[k].configs["1440x900-light-en"].tabs.goal; return g.goal.unavailable.visible && g.unavailableBlankFields === 0 && g.unavailableControls === 0; }), JSON.stringify(Object.fromEntries(["running", "done", "queued"].map((k) => { const g = t[k].configs["1440x900-light-en"].tabs.goal; return [k, { unavail: g.goal.unavailable.visible, fields: g.unavailableBlankFields, controls: g.unavailableControls }]; }))));
}
out.generatedAtEnd = new Date().toISOString();
out.webDigestEnd = webDigest().digest;
fs.writeFileSync(path.join(D, "metrics.json"), JSON.stringify(out, null, 2) + "\n");
console.log("metrics.json written; pass=" + out.pass);
for (const a of out.assertions) console.log(`${a.ok ? "PASS" : "FAIL"} ${a.name} :: ${a.detail}`);
console.log("heights:", JSON.stringify({ evidence: out.targets.evidence, goal: out.targets.goal }), "| confirm:", JSON.stringify({ cov: out.confirmCoverage.coverage, expected: out.confirmCoverage.expected, opened: out.confirmCoverage.opened, probes: out.confirmCoverage.probes.map((p) => `${p.task}:${p.action}:${p.opened ? p.kind || "opened" : "MISS"}`) }));
if (!out.pass && !NO_ASSERT) process.exitCode = 3;
