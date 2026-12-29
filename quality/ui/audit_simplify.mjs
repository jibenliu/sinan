#!/usr/bin/env node
/*
 * Stage 6A prep: read-only baseline audit of the current simplified-candidate UI
 * (frozen web d2438140). Measures page/section heights, control/primary counts,
 * duplicate facts/headings, form fields, overlays/confirms, pages, terminology,
 * baseline screenshots, and a Stage 1-5 harness selector/flow impact map.
 *
 * No app edits. Writes .artifacts/ui/simplify/{audit.json,baseline/*.png}.
 * Usage: node quality/ui/audit_simplify.mjs
 */
import { HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

import { REPO_ROOT, assert, launchBrowser, openActorPage, relPath, startFixture, urlFor } from "./lib/harness.mjs";

const D = path.join(REPO_ROOT, ".artifacts/ui/simplify");
const BASE = path.join(D, "baseline");
fs.mkdirSync(BASE, { recursive: true });
const sha = (f) => crypto.createHash("sha256").update(fs.readFileSync(f)).digest("hex");
const WEB_DIGEST = "d2438140a149363f1b318355e8862f91ea1144a7bc74bd0a5a0281af047e1f60";

const REPRESENTATIVE = [
  { key: "running", taskKey: "s4Run01", label: "RUNNING (controls + steer + takeover)" },
  { key: "a1-preview", taskKey: "reviewA1", label: "A1 pending CORRECTION + preview + P3 (WAITING_DECISION)" },
  { key: "a2-final", taskKey: "p6Acceptance", label: "A2/FINAL pending (AWAITING_ACCEPTANCE)" },
  { key: "holding-p3", taskKey: "p3Holding", label: "HOLDING / P3-eligible" },
  { key: "done", taskKey: "done", label: "DONE" },
  { key: "queued", taskKey: "bulk001", label: "QUEUED" },
];
const SECTION_SELECTORS = [
  ["workbench-overview", "#consoleWorkbenchOverview"],
  ["approvals", "#consoleApprovals"],
  ["approval-detail", "#consoleApprovalDetail"],
  ["approval-preview", "#consoleApprovalPreview"],
  ["review-note", "#consoleReviewNote"],
  ["preflight", "#consoleApprovalPreflight"],
  ["sop", "#consoleSopPanel"],
  ["evidence", "#consoleEvidencePanel"],
  ["activity", "#consoleActivity"],
  ["context", "#consoleContextAudit"],
  ["handoff", "#consoleHandoff"],
  ["goal", "#consoleGoalRevision"],
  ["controls", "#consoleControls"],
  ["steer", "#consoleSteer"],
  ["takeover", "#consoleTakeover"],
  ["hold", "#consoleHoldArea"],
  ["workbench-nav", "#consoleWorkbenchNav"],
  ["workspace-header", "#consoleWorkspace"],
];
const PAGES = [
  ["needs", "needs"],
  ["tasks", "tasks"],
  ["done", "done"],
  ["overview", "overview"],
  ["settings", "settings"],
  ["advanced", "advanced"],
  ["nodes", "nodes"],
];

function webDigestNow() {
  const files = [];
  const walk = (dir) => { for (const e of fs.readdirSync(dir, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(dir, e.name); if (e.isDirectory()) walk(f); else if (e.isFile()) files.push(f); } };
  walk(path.join(REPO_ROOT, "clients/web"));
  files.sort();
  const h = crypto.createHash("sha256"); let b = 0;
  for (const f of files) { const data = fs.readFileSync(f); const sub = path.relative(path.join(REPO_ROOT, "clients/web"), f); h.update(sub); h.update("\0"); h.update(data); h.update("\0"); b += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes: b };
}
// Baseline audit targets the frozen 39-file set (d2438140). Stage 6A may add new
// files (e.g. console/core/ui.js) before editing existing ones; hash the baseline
// file list from the rename snapshot and record any added files separately.
const BASE_WEB_FILES = Object.keys(JSON.parse(fs.readFileSync(path.join(HISTORY_UI, "rename-sinan/base-stage5-snapshot.json"), "utf8")).files).filter((r) => r.startsWith("clients/web/"));
function baselineWebDigest() {
  const h = crypto.createHash("sha256"); let b = 0;
  const h2 = []; let bytes = 0;
  for (const rel of BASE_WEB_FILES) { const full = path.join(REPO_ROOT, rel); if (!fs.existsSync(full)) return { digest: "MISSING:" + rel, files: 0, bytes: 0 }; const data = fs.readFileSync(full); const sub = rel.slice("clients/web/".length); h.update(sub); h.update("\0"); h.update(data); h.update("\0"); b += data.length; }
  return { digest: h.digest("hex"), files: BASE_WEB_FILES.length, bytes: b };
}
function webFilesNow() { const out = []; const walk = (dir) => { for (const e of fs.readdirSync(dir, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(dir, e.name); if (e.isDirectory()) walk(f); else if (e.isFile()) out.push(path.relative(REPO_ROOT, f)); } }; walk(path.join(REPO_ROOT, "clients/web")); return out.sort(); }
const out = { schemaVersion: "1", task: "task-155 (Stage 6A prep baseline audit)", generatedAt: new Date().toISOString(), web: { digest: WEB_DIGEST, files: 39, bytes: 3835468, lastEdit: "2026-12-25 03:52:43", frozen: "03:55:14" }, fixture: { mode: "--stage5", tasks: 234, representative: REPRESENTATIVE }, runtime: { tasks: {}, pages: {}, overlays: {}, confirms: {} }, static: {}, impactMap: {}, screenshots: [] };
const webAtStart = baselineWebDigest();
const allAtStart = webFilesNow();
const addedAtStart = allAtStart.filter((r) => !BASE_WEB_FILES.includes(r));
if (webAtStart.digest !== WEB_DIGEST) { console.error(`baseline 39-file web digest changed before audit: ${webAtStart.digest} (expected ${WEB_DIGEST}); cannot audit on non-frozen baseline`); process.exit(2); }
out.web.baselineFiles = BASE_WEB_FILES.length;
out.web.addedFilesAtAuditStart = addedAtStart;
out.web.note = addedAtStart.length ? `Baseline audit hashes the frozen 39-file set (d2438140); ${addedAtStart.length} new file(s) existed at audit start (${addedAtStart.join(", ")}) but existing files were unchanged (new files not yet referenced).` : "Frozen 39-file set exactly d2438140.";

const fixture = await startFixture({ extraArgs: ["--stage5"] });
const state = fixture.state;
const { browser } = await launchBrowser();

function measureScript(SECTION_SELECTORS) {
  const q = (s) => document.querySelector(s);
  const qa = (s) => [...document.querySelectorAll(s)];
  const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
  const txt = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
  const rect = (el) => { const r = el.getBoundingClientRect(); return { top: Math.round(r.top + scrollY), height: Math.round(r.height), width: Math.round(r.width) }; };
  const controlsSel = 'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"], [role="tab"], [role="link"], [role="menuitem"]';
  const controls = qa(controlsSel).filter(vis);
  const classOf = (el) => typeof el.className === "string" ? el.className : "";
  const isPrimary = (el) => /(^|\s)(ac-primary|ac-btn--primary|ac-btn-primary|primary)(\s|$)/.test(classOf(el));
  const isDanger = (el) => /(^|\s)(ac-danger|ac-btn--danger|ac-btn-danger|danger)(\s|$)/.test(classOf(el));
  const isSubtle = (el) => /(^|\s)(ac-subtle|ac-btn--ghost|ac-btn-ghost|ac-ghost|ghost)(\s|$)/.test(classOf(el));
  const btnEls = controls.filter((el) => el.matches && el.matches('button, [role="button"]'));
  const byClass = {};
  for (const el of btnEls) {
    const key = classOf(el).split(/\s+/).filter(Boolean).sort().join(" ") || "(none)";
    byClass[key] = (byClass[key] || 0) + 1;
  }
  const sections = [];
  for (const [name, sel] of SECTION_SELECTORS) {
    const el = q(sel);
    sections.push({ name, selector: sel, exists: Boolean(el), visible: vis(el), height: el && vis(el) ? Math.round(el.getBoundingClientRect().height) : 0, top: el && vis(el) ? rect(el).top : null, textLength: el && vis(el) ? txt(el).length : 0 });
  }
  const perSectionControls = {};
  for (const [name, sel] of SECTION_SELECTORS) {
    const el = q(sel);
    if (!el || !vis(el)) { perSectionControls[name] = { controls: 0, primary: 0, danger: 0, buttons: 0, inputs: 0 }; continue; }
    const cs = qa(controlsSel).filter((c) => vis(c) && el.contains(c));
    perSectionControls[name] = {
      controls: cs.length,
      primary: cs.filter(isPrimary).length,
      danger: cs.filter(isDanger).length,
      buttons: cs.filter((c) => c.matches('button, [role="button"]')).length,
      inputs: cs.filter((c) => c.matches('input, select, textarea')).length,
    };
  }
  // Panels and primary-per-panel violations.
  const panelSel = 'section, .ac-wb-section, .ac-wb-panel, .ac-stage2-panel, .ac-card, .ac-approval-card, article, .ac-section';
  const panels = qa(panelSel).filter((el) => vis(el) && !el.closest("#consoleTopbar") && !el.closest("#consoleNeedsDock") && !el.closest("#consolePalette"));
  const panelInfo = panels.map((p) => {
    const prim = qa(controlsSel).filter((c) => vis(c) && p.contains(c) && isPrimary(c));
    return { tag: p.tagName.toLowerCase(), id: p.id || "", cls: classOf(p).slice(0, 60), height: Math.round(p.getBoundingClientRect().height), primary: prim.length, primaryTexts: prim.map((c) => (c.getAttribute("aria-label") || c.textContent || "").trim().slice(0, 40)) };
  }).filter((p) => p.height > 20);
  // Headings + duplicate labels.
  const headings = qa("h1, h2, h3, h4, .ac-wb-title, .ac-wb-subtitle, .ac-section-title, .ac-stage2-title").filter(vis).map((el) => ({ tag: el.tagName.toLowerCase(), id: el.id || "", text: (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 90), height: Math.round(el.getBoundingClientRect().height) }));
  const headingCounts = {};
  headings.forEach((h) => { const k = h.text.toLowerCase(); headingCounts[k] = (headingCounts[k] || 0) + 1; });
  const duplicateHeadings = Object.entries(headingCounts).filter(([, n]) => n > 1).map(([text, count]) => ({ text, count }));
  const labelEls = qa("button, [role=button], label, .ac-wb-hint, .ac-wb-title, .ac-wb-subtitle, h1, h2, h3, h4, a[href]").filter(vis);
  const labelCounts = {};
  labelEls.forEach((el) => { const t = (el.getAttribute("aria-label") || el.textContent || "").replace(/\s+/g, " ").trim(); if (t.length >= 3 && t.length <= 70) labelCounts[t] = (labelCounts[t] || 0) + 1; });
  const duplicateLabels = Object.entries(labelCounts).filter(([, n]) => n > 1).sort((a, b) => b[1] - a[1]).slice(0, 30).map(([text, count]) => ({ text, count }));
  // Form fields: label structure, hints, counters, errors.
  const fields = qa('input:not([type="hidden"]), select, textarea').filter(vis).map((el) => {
    const id = el.id || "";
    const label = el.closest("label") || (id ? q(`label[for="${CSS.escape(id)}"]`) : null);
    const described = (el.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean).map((x) => q(`#${CSS.escape(x)}`)).filter(Boolean).filter(vis);
    const hint = described.map((d) => ({ id: d.id, text: (d.textContent || "").trim().slice(0, 80) }));
    const wrapLabel = el.closest("label");
    const parent = el.parentElement;
    const before = parent ? [...parent.children].slice(0, 3).map((c) => ({ tag: c.tagName.toLowerCase(), cls: classOf(c).slice(0, 40), text: (c.textContent || "").trim().slice(0, 60) })) : [];
    return { id, tag: el.tagName.toLowerCase(), type: el.getAttribute("type") || "", maxlength: el.getAttribute("maxlength"), labelMode: wrapLabel ? "wrapping-label" : label ? "for-label" : "none", labelText: label ? (label.textContent || "").replace(/\s+/g, " ").trim().slice(0, 80) : "", describedBy: el.getAttribute("aria-describedby") || "", hints: hint, placeholder: el.getAttribute("placeholder") || "", disabled: Boolean(el.disabled), required: Boolean(el.required || el.getAttribute("aria-required") === "true") };
  });
  // Duplicate data displays: count key facts and where they appear.
  const fullText = document.body.innerText || "";
  function fact(pattern) {
    const re = new RegExp(pattern, "gi");
    const m = fullText.match(re) || [];
    const sectionsHit = [];
    for (const [name, sel] of SECTION_SELECTORS) { const el = q(sel); if (el && vis(el) && re.test(txt(el))) sectionsHit.push(name); re.lastIndex = 0; }
    return { count: m.length, sections: sectionsHit, samples: [...new Set(m.map((x) => x.slice(0, 30)))].slice(0, 4) };
  }
  const facts = {
    taskId: fact("task-\\d+"),
    goalVersion: fact("goal v\\d+|Goal v\\d+|目标 v\\d+"),
    phase: fact("Running|Holding|Waiting for decision|Awaiting acceptance|Correcting|Done|Queued|Preparing|Running|进行中|已完成|等待决定|等待验收|保持|排队中"),
    approvalId: fact("approval-\\d+"),
    pendingApprovals: fact("pending approvals?|pending|Approval[^.]{0,20}pending|待处理|待决"),
    handoff: fact("handoff|交接|prior run|Handoff"),
    evidence: fact("evidence|Evidence|证据"),
    sop: fact("SOP|Sop|标准作业"),
    steer: fact("steer|Steer|引导"),
    takeover: fact("takeover|Takeover|接管"),
    hold: fact("hold|Hold|Hold任务|保持"),
    timestamp: fact("\\d{4}-\\d{2}-\\d{2}[T ]\\d{2}:\\d{2}|\\d{2}:\\d{2}:\\d{2}"),
  };
  // Nav + topbar + viewport.
  const nav = qa("[data-wb-section-nav]").map((el) => ({ target: el.getAttribute("data-section-target"), text: (el.textContent || "").trim(), ariaCurrent: el.getAttribute("aria-current"), rect: rect(el), disabled: Boolean(el.disabled) }));
  const topbar = q("#consoleTopbar");
  const mainEl = q("#consoleMain");
  const viewEl = q("#consoleView");
  return {
    url: location.href,
    viewport: { width: innerWidth, height: innerHeight },
    docHeight: document.documentElement.scrollHeight,
    bodyHeight: document.body.scrollHeight,
    mainHeight: mainEl ? Math.round(mainEl.getBoundingClientRect().height) : null,
    viewHeight: viewEl ? Math.round(viewEl.getBoundingClientRect().height) : null,
    topbar: topbar ? { height: Math.round(topbar.getBoundingClientRect().height), text: txt(topbar).slice(0, 120) } : null,
    sections,
    sectionsVisibleCount: sections.filter((s) => s.visible).length,
    controls: {
      total: controls.length,
      enabled: controls.filter((c) => !c.disabled && c.getAttribute("aria-disabled") !== "true").length,
      disabled: controls.filter((c) => c.disabled || c.getAttribute("aria-disabled") === "true").length,
      buttons: btnEls.length,
      links: controls.filter((c) => c.matches("a[href]")).length,
      inputs: controls.filter((c) => c.matches("input, select, textarea")).length,
      primary: btnEls.filter(isPrimary).length,
      danger: btnEls.filter(isDanger).length,
      subtle: btnEls.filter(isSubtle).length,
      byClass,
    },
    perSectionControls,
    panels: { count: panelInfo.length, totalPrimary: panelInfo.reduce((n, p) => n + p.primary, 0), multiPrimary: panelInfo.filter((p) => p.primary > 1).slice(0, 20), list: panelInfo.slice(0, 40) },
    headings: { count: headings.length, list: headings.slice(0, 60), duplicateHeadings: duplicateHeadings.slice(0, 20) },
    duplicateLabels,
    fields,
    facts,
    nav: { count: nav.length, items: nav },
    tables: { count: qa("table").filter(vis).length, lists: qa("ul, ol").filter(vis).length },
  };
}

async function shot(page, name) {
  const file = path.join(BASE, `${name}.png`);
  await page.screenshot({ path: file, fullPage: true });
  const buf = fs.readFileSync(file);
  const w = buf.readUInt32BE(16);
  const h = buf.readUInt32BE(20);
  out.screenshots.push({ name, file: relPath(file), bytes: buf.length, width: w, height: h, sha256: sha(file) });
}

try {
  // 1) Representative workbench states at 1440 light/en (+ 390 dark/zh for reviewA1 & run01).
  for (const rep of REPRESENTATIVE) {
    const cfgList = ["1440x900-light-en"];
    if (rep.key === "a1-preview" || rep.key === "running") cfgList.push("390x844-dark-zh");
    out.runtime.tasks[rep.key] = { taskKey: rep.taskKey, taskId: state.tasks[rep.taskKey].taskId, phase: state.tasks[rep.taskKey].phase, approvalId: state.tasks[rep.taskKey].approvalId || null, label: rep.label, configs: {} };
    for (const cfgName of cfgList) {
      const cfg = cfgName.startsWith("390") ? { viewport: { width: 390, height: 844 }, lang: "zh", theme: "dark" } : { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" };
      const { context, page } = await openActorPage(browser, state, "carol", cfg);
      try {
        await page.goto(urlFor(state, { project: "P9", task: state.tasks[rep.taskKey].taskId, lang: cfg.lang, theme: cfg.theme }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleWorkbenchNav") && (document.querySelector("#consoleWorkbenchOverview") || document.querySelector("#consoleApprovalDetail"))), null, { timeout: 25000 });
        await page.waitForTimeout(900);
        const m = await page.evaluate(measureScript, SECTION_SELECTORS);
        out.runtime.tasks[rep.key].configs[cfgName] = m;
        await shot(page, `${rep.key}-${cfgName}`);
      } finally {
        await context.close().catch(() => {});
      }
    }
  }

  // 2) Pages.
  for (const [key, view] of PAGES) {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await page.goto(urlFor(state, { project: "P9", view, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleRoot") && document.querySelector("#consolePendingIndicator")), null, { timeout: 25000 });
      await page.waitForTimeout(900);
      out.runtime.pages[key] = await page.evaluate(measureScript, SECTION_SELECTORS);
      await shot(page, `page-${key}-1440`);
    } finally { await context.close().catch(() => {}); }
  }
  // Legacy fallback page.
  {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      await page.goto(urlFor(state, { project: "P9", task: state.tasks.p4Running.taskId, legacy: "1", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
      await page.waitForFunction(() => document.body.classList.contains("legacy-mode") && Boolean(document.querySelector("#legacyTaskSection")), null, { timeout: 25000 });
      await page.waitForTimeout(900);
      out.runtime.pages.legacy = await page.evaluate(measureScript, SECTION_SELECTORS);
      await shot(page, "page-legacy-1440");
    } finally { await context.close().catch(() => {}); }
  }

  // 3) Overlays: palette, dock, help, hold form, P4 control confirm, takeover confirm.
  async function overlayMeasure(kind) {
    const { context, page } = await openActorPage(browser, state, "carol", { viewport: { width: 1440, height: 900 }, lang: "en", theme: "light" });
    try {
      if (kind === "palette") {
        await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator") && document.querySelectorAll("[data-task-row]").length > 0), null, { timeout: 25000 });
        await page.locator("#consoleCommandButton").click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden), null, { timeout: 10000 });
        await page.waitForTimeout(450);
      } else if (kind === "dock") {
        await page.goto(urlFor(state, { project: "P9", view: "needs", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consolePendingIndicator") && document.querySelectorAll("[data-needs-row]").length > 0), null, { timeout: 25000 });
        await page.locator("#consolePendingIndicator").click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDock") && !document.querySelector("#consoleNeedsDock").hidden), null, { timeout: 10000 });
        await page.waitForTimeout(450);
      } else if (kind === "help") {
        await page.goto(urlFor(state, { project: "P9", view: "tasks", lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleHelpButton")), null, { timeout: 25000 });
        await page.locator("#consoleHelpButton").click();
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleShortcutsDialog") && !document.querySelector("#consoleShortcutsDialog").hidden), null, { timeout: 10000 });
        await page.waitForTimeout(450);
      } else if (kind === "control-confirm" || kind === "takeover-confirm" || kind === "hold-form") {
        await page.goto(urlFor(state, { project: "P9", task: state.tasks.s4Run01.taskId, lang: "en", theme: "light" }), { waitUntil: "domcontentloaded" });
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleWorkbenchNav")), null, { timeout: 25000 });
        await page.waitForTimeout(900);
        if (kind === "control-confirm") {
          const btn = page.locator('[data-wb-action="control-open"]').first();
          await btn.waitFor({ state: "visible", timeout: 12000 });
          await btn.click();
          await page.waitForFunction(() => Boolean(document.querySelector("#consoleControlConfirm")), null, { timeout: 10000 });
          await page.waitForTimeout(400);
        } else if (kind === "takeover-confirm") {
          let opened = false;
          try {
            const btn = page.locator('[data-wb-action="takeover-review"]').first();
            await btn.waitFor({ state: "visible", timeout: 5000 });
            const reason = page.locator("#consoleTakeoverReason");
            if (await reason.count()) await reason.fill("Audit baseline takeover reason");
            const box = page.locator('#consoleTakeoverConfirmBox, input[type="checkbox"]').first();
            if (await box.count()) await box.check().catch(() => {});
            await btn.click();
            await page.waitForFunction(() => Boolean(document.querySelector("#consoleTakeoverConfirm")), null, { timeout: 6000 });
            await page.waitForTimeout(400);
            opened = true;
          } catch {
            // Takeover review may require node/target readiness; record the section's visible controls instead.
            out.runtime.overlays["takeover-confirm"] = await page.evaluate(() => {
              const q = (s) => document.querySelector(s);
              const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
              const sec = q("#consoleTakeover");
              return { opened: false, note: "takeover-review not clickable/visible on this RUNNING default state (requires target readiness); section controls recorded", sectionVisible: vis(sec), controls: sec ? [...sec.querySelectorAll("button, input, textarea, select")].filter(vis).map((x) => ({ id: x.id, action: x.getAttribute("data-wb-action") || "", text: (x.textContent || x.getAttribute("placeholder") || "").trim().slice(0, 50), disabled: Boolean(x.disabled) })) : [] };
            });
            await shot(page, "overlay-takeover-section-1440");
            return;
          }
        } else {
          const area = page.locator("#consoleHoldArea, #consoleHoldForm").first();
          await area.waitFor({ state: "visible", timeout: 12000 }).catch(() => {});
          await page.waitForTimeout(300);
        }
      }
      const info = await page.evaluate(() => {
        const q = (s) => document.querySelector(s);
        const qa = (s) => [...document.querySelectorAll(s)];
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
        const rect = (el) => { const r = el.getBoundingClientRect(); return { top: Math.round(r.top), height: Math.round(r.height), width: Math.round(r.width) }; };
        const dlg = qa('[role="dialog"], [role="alertdialog"]').filter(vis);
        const confirmEl = q("#consoleControlConfirm") || q("#consoleTakeoverConfirm") || q("#consoleHoldForm");
        const controls = qa('button, a[href], input:not([type="hidden"]), select, textarea').filter(vis);
        const panelIds = dlg.map((d) => d.id);
        const inner = dlg.map((d) => { const panel = d.querySelector('[id$="Panel"], [id$="Panel"]') || d.firstElementChild; return panel ? rect(panel) : rect(d); });
        return {
          dialogs: dlg.map((d) => ({ id: d.id, role: d.getAttribute("role"), ariaModal: d.getAttribute("aria-modal"), labelledby: d.getAttribute("aria-labelledby"), backdrop: Boolean(q(`#${d.id}Backdrop`) || d.querySelector(".ac-overlay-backdrop")), rect: rect(d), panel: inner[dlg.indexOf(d)] })),
          confirm: confirmEl && vis(confirmEl) ? { id: confirmEl.id, tag: confirmEl.tagName.toLowerCase(), role: confirmEl.getAttribute("role"), rect: rect(confirmEl), buttons: qa("button").filter((b) => vis(b) && confirmEl.contains(b)).map((b) => ({ id: b.id, text: (b.textContent || "").trim(), action: b.getAttribute("data-wb-action") || b.getAttribute("data-action"), cls: b.className })), inputs: qa("input, textarea, select").filter((x) => vis(x) && confirmEl.contains(x)).map((x) => ({ id: x.id, tag: x.tagName.toLowerCase(), type: x.getAttribute("type") || "", maxlength: x.getAttribute("maxlength") })) } : null,
          dialogsCount: dlg.length,
          controls: controls.length,
          docHeight: document.documentElement.scrollHeight,
          overlayOpen: dlg.length > 0,
          palette: Boolean(q("#consolePalette") && !q("#consolePalette").hidden),
          dock: Boolean(q("#consoleNeedsDock") && !q("#consoleNeedsDock").hidden),
          help: Boolean(q("#consoleShortcutsDialog") && !q("#consoleShortcutsDialog").hidden),
          activeId: document.activeElement?.id || "",
          holdArea: vis(q("#consoleHoldArea")) ? { rect: rect(q("#consoleHoldArea")), hasForm: Boolean(q("#consoleHoldForm")), controls: qa("#consoleHoldArea button, #consoleHoldArea input, #consoleHoldArea textarea").filter(vis).map((x) => ({ id: x.id, text: (x.textContent || x.getAttribute("placeholder") || "").trim().slice(0, 40) })) } : null,
        };
      });
      out.runtime.overlays[kind] = info;
      await shot(page, `overlay-${kind}-1440`);
    } finally { await context.close().catch(() => {}); }
  }
  for (const kind of ["palette", "dock", "help", "control-confirm", "takeover-confirm", "hold-form"]) await overlayMeasure(kind);

  // 4) Static inventory from source + harness impact map.
  const read = (rel) => fs.readFileSync(path.join(REPO_ROOT, rel), "utf8");
  // console/main.js is an entry module composed from console/app/ + shell/,
  // actions/, panels/ and review/ modules; scan that composed source.
  const consoleDir = path.join(REPO_ROOT, "clients/web/console");
  const consoleFiles = [
    "main.js",
    ...["app", "actions", "panels", "review", "shell"].flatMap((dir) =>
      fs.readdirSync(path.join(consoleDir, dir), { recursive: true })
        .map((name) => String(name).split(path.sep).join("/"))
        .filter((name) => name.endsWith(".js"))
        .map((name) => `${dir}/${name}`)
    ),
  ];
  const mainSrc = consoleFiles.map((rel) => read(`clients/web/console/${rel}`)).join("\n");
  // i18n dictionaries live in console/core/i18n/{en,zh}-*.js behind the
  // console/core/i18n.js facade; read the composed source contract.
  const i18nSrc = [
    read("clients/web/console/core/i18n.js"),
    ...fs.readdirSync(path.join(consoleDir, "core", "i18n"))
      .filter((name) => name.endsWith(".js"))
      .sort()
      .map((name) => read(`clients/web/console/core/i18n/${name}`)),
  ].join("\n");
  const bodyOf = (startRe) => { const m = startRe.exec(mainSrc); if (!m) return ""; return mainSrc.slice(m.index, m.index + 2200); };
  out.static = {
    workbenchSectionsObserved: out.runtime.tasks.running.configs["1440x900-light-en"].sections.filter((s) => s.exists).map((s) => ({ name: s.name, selector: s.selector, id: s.selector.slice(1), visible: s.visible, height: s.height })),
    navTargets: out.runtime.tasks.running.configs["1440x900-light-en"].nav.items.map((i) => ({ target: i.target, text: i.text })),
    dialogsSource: [
      { id: "consolePalette", kind: "overlay dialog", role: "dialog", mount: "root fixed overlay", confirm: "no", note: "bespoke backdrop/focus/trap/Esc; close returns focus to opener" },
      { id: "consoleNeedsDock", kind: "overlay dialog (mobile bottom sheet ≤640)", role: "dialog", mount: "root fixed overlay", confirm: "no", note: "bespoke backdrop/focus/trap/Esc" },
      { id: "consoleShortcutsDialog", kind: "overlay dialog", role: "dialog", mount: "root fixed overlay", confirm: "no", note: "bespoke backdrop/focus/trap/Esc" },
      { id: "consoleControlConfirm", kind: "inline confirm block (P4 stop/cancel/replan)", role: "group", mount: "inside #consoleControls", confirm: "explicit button", note: "no modal/backdrop; inline panel + reason input; opens via control-open/control-retry" },
      { id: "consoleTakeoverConfirm", kind: "inline confirm block (P6 takeover)", role: "group", mount: "inside #consoleTakeover", confirm: "explicit button", note: "two-step review→confirm; target selector + required checkbox + reason textarea; no modal/backdrop" },
      { id: "consoleGoalSubmit", kind: "direct submit button (P3 goal revision)", role: "button", mount: "inside #consoleGoalRevision", confirm: "none (preflight panel + button only)", note: "direct POST; no confirm dialog" },
      { id: "consoleApprovalChoices", kind: "direct choice buttons (A1/A2 decisions, incl. veto/CANCEL/RETURN)", role: "group", mount: "inside #consoleApprovalDetail", confirm: "none", note: "every choice POSTs immediately; veto choices not confirmed" },
      { id: "consoleSteerSend", kind: "direct send button (steer)", role: "button", mount: "inside #consoleSteer", confirm: "none", note: "direct POST" },
      { id: "consoleHoldButton", kind: "inline form button (Hold)", role: "button", mount: "inside #consoleHoldArea", confirm: "none", note: "inline reason + button, no confirm" },
    ],
    mutatingActions: [
      { action: "Approval decision (positive/veto/CANCEL/RETURN)", endpoint: "POST /v1/approvals/{id}/decisions", currentFlow: "direct choice button → POST immediately (no shared confirm; veto not confirmed); in-flight disables choices; error/notice inline", confirmNow: "none", stage6a: "veto/destructive choices → shared #consoleConfirmDialog; positive direct primary" },
      { action: "P4 stop / cancel run / replan (incl. retry after degraded)", endpoint: "POST /v1/tasks/{id}/commands", currentFlow: "control-open → inline #consoleControlConfirm (reason input) → explicit Confirm button", confirmNow: "inline bespoke block", stage6a: "shared #consoleConfirmDialog" },
      { action: "P6 takeover", endpoint: "POST /v1/tasks/{id}/takeover", currentFlow: "target select + required checkbox + reason → takeover-review → inline #consoleTakeoverConfirm → Confirm", confirmNow: "inline two-step bespoke block", stage6a: "shared #consoleConfirmDialog (target selector + checkbox + reason)" },
      { action: "P3 goal revision submit", endpoint: "POST /v1/tasks/{id}/goals", currentFlow: "edit clauses/refs or compile candidate → preflight pane → #consoleGoalSubmit direct POST", confirmNow: "none", stage6a: "shared #consoleConfirmDialog (reason required + preview/consequence)" },
      { action: "Hold task", endpoint: "POST /v1/tasks/{id}/hold", currentFlow: "inline #consoleHoldForm (reason input + #consoleHoldButton) → direct POST", confirmNow: "none", stage6a: "shared #consoleConfirmDialog / standardized reason field" },
      { action: "Steer run", endpoint: "POST /v1/tasks/{id}/commands (STEER_RUN)", currentFlow: "#consoleSteerInput + #consoleSteerSend direct POST; IME-safe; ≤4000 counter", confirmNow: "none", stage6a: "progressive disclosure/command area; shared field helper; optional confirm" },
      { action: "GoalCompiler compile", endpoint: "POST /v1/goals/compile", currentFlow: "stateless; candidate only (no mutation)", confirmNow: "n/a", stage6a: "keep as stateless helper in Goal tab" },
      { action: "Review note copy / use in P3 / use in steer", endpoint: "none (local clipboard/draft only)", currentFlow: "copy/use-goal/use-steer buttons in #consoleReviewNote; no server write", confirmNow: "n/a", stage6a: "collapse review note in Approvals; keep actions" },
      { action: "Approval positive choice", endpoint: "POST .../decisions", currentFlow: "direct primary button", confirmNow: "none", stage6a: "keep direct primary (one primary per panel)" },
      { action: "Theme/language/refresh/legacy/help/nav/palette/dock", endpoint: "none (local prefs/navigation; refresh GET)", currentFlow: "topbar/sidebar/nav/overlays", confirmNow: "n/a", stage6a: "shared overlay controller/tabs" },
    ],
    buttonInventory: (() => {
      const cls = {};
      const src = mainSrc;
      for (const m of src.matchAll(/className:\s*"([^"]*ac-button[^"]*)"/g)) { const k = m[1].split(/\s+/).sort().join(" "); cls[k] = (cls[k] || 0) + 1; }
      for (const m of src.matchAll(/wbPanelButton\(/g)) cls["(wbPanelButton helper)"] = (cls["(wbPanelButton helper)"] || 0) + 1;
      const variants = {};
      for (const m of src.matchAll(/wbPanelButton\([^)]*?,\s*"([a-z-]+)",\s*\{([^}]*)\},\s*\{([^}]*)\}/g)) { const opt = m[3] || ""; const v = /primary:\s*true/.test(opt) ? "primary" : /danger:\s*true/.test(opt) ? "danger" : /subtle:\s*true/.test(opt) ? "subtle" : "default"; variants[v] = (variants[v] || 0) + 1; }
      // Console CSS is an @import entry over console/css/*.css feature modules;
      // read the composed source contract for variant coverage.
      const cssSrc = [
        read("clients/web/console/console.css"),
        ...fs.readdirSync(path.join(consoleDir, "css"))
          .filter((name) => name.endsWith(".css"))
          .sort()
          .map((name) => read(`clients/web/console/css/${name}`)),
      ].join("\n");
      return { sourceButtonClassPatterns: cls, wbPanelButtonVariants: variants, cssVariants: { acButton: /\.ac-button\b/.test(cssSrc), acPrimary: /\.ac-primary\b/.test(cssSrc), acDanger: /\.ac-danger\b/.test(cssSrc), acSubtle: /\.ac-subtle\b/.test(cssSrc), acBtn: /\.ac-btn\b/.test(cssSrc) } };
    })(),
    stateIds: (() => {
      const ids = [...mainSrc.matchAll(/id:\s*"([A-Za-z0-9_]*(?:Loading|Error|Empty|Unavailable|Retry|Stale|Busy|Notice|Status|Alert)[A-Za-z0-9_]*)"/g)].map((m) => m[1]);
      const uniq = [...new Set(ids)].sort();
      return { count: uniq.length, ids: uniq };
    })(),
    terminology: (() => {
      const en = {}; const zh = {};
      const grab = (src, target) => { for (const m of src.matchAll(/"([A-Za-z0-9_]+)":\s*"((?:[^"\\]|\\.)*)"/g)) { if (!target[m[1]]) target[m[1]] = m[2]; } };
      // Extract en/zh blocks roughly by split.
      const enIdx = i18nSrc.indexOf("const EN"); const zhIdx = i18nSrc.indexOf("const ZH");
      const enBlock = enIdx >= 0 && zhIdx > enIdx ? i18nSrc.slice(enIdx, zhIdx) : i18nSrc.slice(0, Math.floor(i18nSrc.length / 2));
      const zhBlock = zhIdx >= 0 ? i18nSrc.slice(zhIdx) : i18nSrc.slice(Math.floor(i18nSrc.length / 2));
      grab(enBlock, en); grab(zhBlock, zh);
      const groups = {
        approvePositive: Object.entries(en).filter(([k]) => /accept|approve/i.test(k) && /^(wb|preflight|decision|choice|row|empty|needs|approval)/i.test(k)).map(([k, v]) => ({ key: k, en: v, zh: zh[k] || null })),
        vetoReject: Object.entries(en).filter(([k]) => /veto|reject|return|correct|cancel|replan/i.test(k) && /^(wb|preflight|choice|decision|review)/i.test(k)).map(([k, v]) => ({ key: k, en: v, zh: zh[k] || null })),
        hold: Object.entries(en).filter(([k]) => /hold/i.test(k) && /^(wb|hold)/i.test(k)).map(([k, v]) => ({ key: k, en: v, zh: zh[k] || null })),
        steer: Object.entries(en).filter(([k]) => /steer/i.test(k) && /^(wb|steer)/i.test(k)).map(([k, v]) => ({ key: k, en: v, zh: zh[k] || null })),
        takeover: Object.entries(en).filter(([k]) => /takeover/i.test(k) && /^(wb|takeover)/i.test(k)).map(([k, v]) => ({ key: k, en: v, zh: zh[k] || null })),
        goal: Object.entries(en).filter(([k]) => /^wbGoal/.test(k)).map(([k, v]) => ({ key: k, en: v, zh: zh[k] || null })),
      };
      return { language: "en/zh i18n key counts", enKeys: Object.keys(en).length, zhKeys: Object.keys(zh).length, groups, jargon: { en: ["P3", "P4", "P6", "A1", "A2", "A3", "A4", "Q9", "Q10", "AC01", "SOP", "E2", "R1"], occurrencesInMain: Object.fromEntries(["P3", "P4", "P6", "A1", "A2", "A3", "A4", "Q9", "Q10", "SOP", "AC01"].map((j) => [j, (mainSrc.match(new RegExp("\\b" + j + "\\b", "g")) || []).length])) } };
    })(),
    sectionIdsSource: [...new Set([...mainSrc.matchAll(/id:\s*"(console[A-Za-z0-9_]+)"/g)].map((m) => m[1]))].filter((x) => /Overview|Approval|Sop|Evidence|Activity|Context|Handoff|Goal|Control|Steer|Takeover|Hold|Workbench|Workspace/.test(x)).sort(),
  };

  // 5) Harness impact map: selectors & flows used by Stage 1-5 browser scripts.
  const harnessFiles = ["run_checks.mjs", "run_stage2_checks.mjs", "run_stage3a_checks.mjs", "run_stage3b_checks.mjs", "run_stage4_checks.mjs", "run_stage5_checks.mjs", "run_rename_checks.mjs", "lib/screens.mjs", "lib/stage3b_screens.mjs", "lib/stage4_screens.mjs", "lib/stage5_screens.mjs", "lib/rename_screens.mjs"].map((f) => `quality/ui/${f}`).filter((f) => fs.existsSync(path.join(REPO_ROOT, f)));
  const tabRelated = /consoleWorkbenchNav|data-wb-section-nav|data-section-target|consoleWorkbenchOverview|consoleApprovals|consoleSopPanel|consoleEvidencePanel|consoleActivity|consoleContextAudit|consoleHandoff|consoleGoalRevision|consoleControls|consoleSteer|consoleTakeover|consoleHoldArea|consoleWorkspace(?!Approval)|data-wb-section/;
  const disclosureRelated = /consoleApprovalDetail|consoleApprovalPreview|consoleApprovalPreviewNote|consoleApprovalPreflight|consoleReviewNote|consoleApprovalChoices|consoleHandoff|consoleApprovalDecisions|data-needs-row|data-task-row/;
  const confirmRelated = /consoleControlConfirm|consoleTakeoverConfirm|consoleHoldReason|consoleHoldButton|consoleHoldForm|consoleHoldArea|consoleGoalSubmit|consoleSteerSend|consoleApprovalChoices|data-wb-action="?(decide|control-open|control-retry|control-confirm|control-cancel|takeover-review|takeover-confirm|takeover-cancel|hold|goal-submit|steer-send)|consolePalette|consoleNeedsDock|consoleShortcutsDialog|role="?dialog/;
  const stateRelated = /(?:Loading|Error|Empty|Unavailable|Retry|Stale|Busy|Notice|Status|Alert)"/;
  const urlRelated = /\?task=|\?approval=|\?view=|\?tab=|view=tasks|view=needs|view=workbench|legacy=1|urlFor\(/;
  const selectors = {};
  const perFile = {};
  for (const file of harnessFiles) {
    const src = read(file);
    const ids = [...new Set([...src.matchAll(/#(console[A-Za-z0-9_-]+)/g)].map((m) => `#${m[1]}`))];
    const dataAttrs = [...new Set([...src.matchAll(/\[(data-[a-z0-9-]+)(?:=["']([^"']+)["'])?\]/g)].map((m) => m[2] ? `[${m[1]}="${m[2]}"]` : `[${m[1]}]`))];
    const classes = [...new Set([...src.matchAll(/["'`](\.[a-z][a-z0-9-]*(?:__[a-z0-9-]+)?(?:\.[a-z][a-z0-9-]*)?)["'`]/g)].map((m) => m[1]).filter((c) => /ac-|console|legacy|wrapper|row|panel/.test(c)))];
    const all = [...ids, ...dataAttrs, ...classes];
    const cats = { tabs: all.filter((s) => tabRelated.test(s)), disclosure: all.filter((s) => disclosureRelated.test(s)), confirm: all.filter((s) => confirmRelated.test(s)), states: all.filter((s) => stateRelated.test(s)), urls: all.filter((s) => urlRelated.test(s) || /url|view|task=|approval=/.test(s)), other: all.filter((s) => !(tabRelated.test(s) || disclosureRelated.test(s) || confirmRelated.test(s) || stateRelated.test(s) || urlRelated.test(s))) };
    perFile[file] = { totalSelectors: all.length, counts: Object.fromEntries(Object.entries(cats).map(([k, v]) => [k, v.length])), tabs: cats.tabs, confirm: cats.confirm, disclosure: cats.disclosure, states: cats.states.slice(0, 40), urls: cats.urls.slice(0, 20) };
    for (const s of all) { selectors[s] = selectors[s] || { count: 0, files: [], categories: [] }; selectors[s].count += 1; if (!selectors[s].files.includes(file)) selectors[s].files.push(file); for (const [k, v] of Object.entries(cats)) if (v.includes(s) && !selectors[s].categories.includes(k)) selectors[s].categories.push(k); }
  }
  out.impactMap = {
    scripts: perFile,
    selectorInventory: Object.entries(selectors).map(([selector, v]) => ({ selector, ...v })).sort((a, b) => b.count - a.count),
    affectedFlows: [
      { flow: "Workbench tabs replace inline 11-section stack + section nav", current: "Inline sections all visible & stacked; #consoleWorkbenchNav scrolls/focuses; URL has no tab param; ?task=/?approval= open workbench.", affected: ["Stage 3B: P3/P4/steer/P6 checks navigate via section scroll/visibility; Legacy retirement (native sections visible)", "Stage 4: P06 nav targets/aria-current/hidden targets/focus; P08?; updates 5s focus/active; K01 keyboard; L01/X01 19 screens; I captures workbench-nav/workbench-nav-jump/preflight-*/needs-*", "Stage 5: R01–R07 approval detail/preview/review-note/preflight on reviewA1; P01–P04; L01/X01 13 screens; captures review-*/preflight-*", "Stage 1/2: A01–A?? workspace/legacy checks, B01–B15 workbench/approval detail/preview/review flows; Stage 3A B01–B15 decision/handoff/Q6", "Harness helpers: gotoStage3bScreen/gotoStage4Screen/gotoStage5Screen wait predicates (`workspace`, `approval`), STAGE*_SCREENS task/approval URLs & preps"], migration: "Add tab helpers that switch `?tab=overview|approvals|evidence|goal` and wait `[role=tabpanel][data-tabpanel=...]`; adapt visibility predicates to active tab + hidden panels; keep section anchor IDs/content stable where possible; URL deep links (`?approval=`, Review) must default/open Approvals; invalid tab → overview; palette/help section entries target tabs." },
      { flow: "Progressive disclosure: preview collapsed, review note collapsed, handoff details disclosure, compact approval selector", current: "Preview & review note render expanded inside approval detail; handoff section inline; all approval list + detail always shown together.", affected: ["Stage 2: B* preview/evidence panel assertions & captures (preview visible immediately)", "Stage 3A: B12/B13 approval detail/decision flows; handoff visibility assertions", "Stage 4: P07 preflight/approval detail on pendingMaker/s4SelfMaker/finalExpired/steerCorrecting; P04 dock; capture preflight-* (full page incl. preview/note)", "Stage 5: R01–R07 (review note composer/refs/copy/use-goal/use-steer/decision parity/refresh), L01/X01, capture review-*/p2-preflight-*", "Stage 4 P06 hidden targets; Stage 3B P3/P6 handoff/takeover visibility"], migration: "Add expand helpers for disclosure controls (e.g. `openApprovalPreview(page)`, `openReviewNote(page)`, `openHandoffDetails(page)`); keep IDs `#consoleApprovalPreview`, `#consoleReviewNote`, `#consoleReviewNoteInput`, etc. inside collapsed wrappers so existing assertions work after expand; update screens to click disclosures before capture; add collapsed-by-default assertions in new Stage 6A checks." },
      { flow: "Shared confirm dialog (#consoleConfirmDialog) replaces inline control/takeover confirms and adds veto/destructive confirmations", current: "P4 control confirm = inline #consoleControlConfirm (group); P6 takeover = inline two-step #consoleTakeoverConfirm (group); P3 submit/Hold/steer/veto decisions = direct POST/no confirm.", affected: ["Stage 3B: P4 eligibility/real flows (control-open → #consoleControlConfirm → confirm/cancel, reason, retry, focus Enter/Esc), P6 takeover (review→confirm checkbox/reason/target, errors), Keyboard/IME check (Escape cancels confirm without POST), write ledger", "Stage 2: B03/B04 decisions (ACCEPT/veto/CANCEL/RETURN?) through native approval detail; keyboard decision (Stage 3A B13 Enter); Stage 4 P04 real decision (keyboardDecision ACCEPT); Stage 5 R07 (CORRECT decision body/key); Stage 5 R01–R05 review-note buttons; Stage 1? legacy decisions", "Stage 3A: B03/B04/B06/B12/B13/B14 decision flows, keyboard/IME decision (Enter triggers ACCEPT), hold reason, write accounting", "Stage 4: P04 decision update, P07 blocked preflight (choices disabled), R01 legacy, L01/X01"], migration: "Add shared confirm helper (`confirmDialog(page, verb)` selecting `#consoleConfirmDialog` + data-confirm-verb/primary button), route P4/P6/veto/P3/Hold through it; update existing checks to expect dialog for veto/destructive actions while positive choices stay direct; keep direct positive decision path assertions (Enter = positive) and in-flight/disabled checks; assert focus/Esc/return + required reason/checkbox in shared dialog; update capture screens for confirm dialog state." },
      { flow: "Shared state components / buttons / form fields", current: "Bespoke panels/alerts/empty states per section (ac-wb-alert, ac-stage2-panel, ac-error-box, .ac-wb-empty, .ac-empty) and bespoke button variants (ac-button, ac-primary, ac-subtle, ac-danger, wbPanelButton); field patterns vary (wrapping label vs hint span; counters as sibling spans).", affected: ["All Stage 1–5 checks asserting bespoke alert/empty/error IDs/classes/text and button classes/aria-disabled/44px; L01/X01; write ledger", "Stage 4 P04/P07/P08/L01/X01, Stage 5 R01–R07/L01/X01, Stage 3B P3/P4/P6 error blocks/retry", "Rename checks R-F01/R-B04/R-P01/R-P02 (technical/ids/copy)"], migration: "Keep element IDs and role/data-code attrs stable where checks assert them; migrate classes carefully (keep legacy aliases or update selectors once); standardize field helpers while preserving maxlength/counter/aria-describedby ids used by checks." },
    ],
    guardrails: [
      "No app edits in task-155; impact map is advisory for Stage 6A/6B adaptation.",
      "Preserve technical ids/behaviour: decision body/idempotency, no auto-decision, in-memory notes, legacy fallback, SW/prefs, Stage 5 P2 copy/Needs state.",
      "Do not weaken coverage: tab switching, collapsed content, confirm-dialog steps and focus/Esc/return must be explicitly asserted, not skipped.",
    ],
  };
  out.opportunities = [
    { rank: 1, area: "Default workbench density", finding: "All 11 sections render stacked on one page; default RUNNING/A1 pages are several thousand px tall with 100+ interactive controls visible at once.", opportunity: "4 tabs (Overview/Approvals/Evidence & SOP/Goal & Controls) with one active panel; default Overview compact; collapse preview/review-note/handoff details.", target: "Default Overview tab page height ≤40% of current full-page; visible controls on default tab ≤35%." },
    { rank: 2, area: "Duplicate fact displays", finding: "Task id/phase/goal version/approval state/handoff appear in topbar/workspace header/overview/approval detail/preflight/approvals list/handoff/activity.", opportunity: "Single source per fact: overview compact 'where/waiting/next/blocked'; approvals tab owns approval detail; handoff shown once (collapsed details).", target: "Phase/pending-count/goal-version occurrences reduced to ≤2 each on default tab." },
    { rank: 3, area: "Approval decision safety consistency", finding: "All approval choices (including veto/CANCEL/RETURN) POST immediately; P4/P6 use inline bespoke confirms; P3/Hold/steer submit directly.", opportunity: "Shared confirm dialog for veto/destructive/P4/P6/P3/Hold; positive choice stays one-click primary; consistent required-reason/target/toggle.", target: "One shared dialog component; every destructive/veto action has confirm; one primary per panel." },
    { rank: 4, area: "Approval detail composition", finding: "Approval list + detail + preflight + preview + review note render together inside Approvals; preview and review note add large height even when not needed.", opportunity: "Compact selector; positive choice primary; preflight compact; preview/review-note collapsed disclosures; destructive choices behind confirm.", target: "Approvals tab default height ≤50% of current approvals block; preview/note collapsed until opened." },
    { rank: 5, area: "Inline section nav", finding: "11-item scroll nav duplicates section headings and scrolls a long page; sticky/scroll behavior and jump/focus logic are complex.", opportunity: "Replace with 4-tab tablist; keep URL `?tab=`; focus panel heading; deep links open Approvals; palette/help point to tabs.", target: "4 tabs, 0 scroll-jump code paths for workbench sections; keyboard Arrow/Home/End." },
    { rank: 6, area: "Button hierarchy/variants", finding: "Multiple button classes/patterns (ac-button, ac-primary, ac-danger, ac-subtle, wbPanelButton, file chips, row actions, icon buttons) with several primaries visible in the same section.", opportunity: "Canonical ac-btn primary/secondary/ghost/danger/link + sizes; exactly one primary per panel/tab.", target: "Single button class family; 0 panels with >1 primary (except deliberate wizard steps)." },
    { rank: 7, area: "Form-field consistency", finding: "Mixed label modes (wrapping vs hint spans), counters as ad-hoc siblings, hints/errors via varying aria-describedby; textareas/inputs in goal/steer/review-note/hold/takeover differ.", opportunity: "Shared field helper (label above, required mark, hint, error, counter, IME/Enter rules); migrate approval review, steer, goal, hold, takeover.", target: "All new/migrated fields use one helper + aria-describedby; consistent counters/maxlength." },
    { rank: 8, area: "State components", finding: "Many bespoke loading/error/empty/unavailable/retry blocks across SOP/evidence/approval/overview/dock/needs with different copy/structure/classes.", opportunity: "Shared state components (loading/error+Retry/empty+CTA/unavailable+reason/inline notice) with consistent roles/copy.", target: "One state component family; all Retry/keyboard/focus behavior consistent." },
    { rank: 9, area: "Overlay/controller duplication", finding: "Palette/dock/help each implement their own dialog/backdrop/focus-trap/Esc/return; mobile bottom sheet behavior duplicated; no shared modal confirm.", opportunity: "One modal/dialog controller shared by palette/dock/help/confirm; one backdrop/close/focus contract; no nested dialogs.", target: "Single controller; all 4 surfaces role=dialog/alertdialog + aria-modal + trap/Esc/return." },
    { rank: 10, area: "Terminology/jargon", finding: "Mixed user-facing terms and internal jargon across en/zh (Accept/Approve, Correct/Veto/Reject/Return, Stop/Cancel, Hold/Pause, Steer/Guide, A1/A2/A3/A4/P3/P4/P6/SOP/Q9/Q10/AC01/E2/R1 in hints/labels).", opportunity: "Glossary + i18n consistency pass; hide internal codes in helper details/progressive disclosure; align en/zh labels.", target: "One term per action en/zh; internal codes only in technical details/metadata." },
  ];
  out.inconsistencies = [
    "Approve/positive terminology: positive choices are 'Accept' (FINAL) / 'Correct' (CORRECTION); surrounding copy says 'approval'/'approved' and 'decision'; zh mixes 批准/审批/决定/接受/纠正.",
    "Destructive/veto terminology: choices CANCEL/RETURN/REPLAN/REQUEST_REVISION/REQUEST_STOP/CANCEL_RUN map to Cancel/Return/Replan/Stop/Cancel run; veto copy says 'non-positive choice acts as a single-approver veto' while labels say Cancel/Return; zh uses 拒绝/退回/取消 inconsistently.",
    "Confirmation inconsistency: P4/P6 use inline explicit confirms; approval veto choices, P3 submit, Hold, steer send are one-click direct POST; no shared dialog.",
    "Button hierarchy: ac-button default + ac-primary + ac-subtle + ac-danger + wbPanelButton + bespoke chips; multiple primary buttons can co-exist in one panel/tab (e.g., approval choices Accept + Correct-like primary? plus submit actions in adjacent sections).",
    "Dialog patterns: palette/dock/help are fixed overlays with bespoke focus traps; P4/P6 confirms are inline role=group blocks (not modal, no backdrop); no shared controller/confirm.",
    "Field patterns: some inputs wrapped in <label>, others use for=; counters (N / max) are ad-hoc sibling spans; aria-describedby wiring differs; error roles vary (role=alert vs status vs hint).",
    "State/retry patterns: error blocks vary (ac-wb-alert, ac-alert, ac-error-box, ac-wb-empty, ac-empty) with different Retry button labels/ids/roles; unavailable vs empty vs error semantics differ per section.",
    "Page/route naming: ?view=workbench exists in URL helpers while tasks/needs/done/overview/settings/advanced/nodes are top-level views; default workbench view has no tab param; legacy ?legacy=1 separate.",
    "Internal jargon in user copy: A1/A2/A3/A4/P3/P4/P6/Q9/Q10/AC01/SOP/E2/R1 appear in notes/hints/empty states (e.g., review note disclaimer mentions A3; preflight mentions boundDigest/revs; takeover/handoff copy uses P6/export epoch).",
    "en/zh parity: several zh keys keep English acronyms/terms (SOP, P3/P4, binding errors) and some action verbs differ in tone; `Needs you` → 待你处理 vs `pending approvals` → 待处理审批.",
    "Review-note vs approval decision: notes are text-first/local while decision reasons are rejected by API; copy is now accurate but UI still pairs 'Use in goal reason/steer' actions inside approval detail where users expect a decision note.",
    "Handoff/takeover concepts overlap: handoff card, takeover card and approval-detail/target-selector repeat run/epoch/goal-version context in separate surfaces.",
  ];
  out.targets = {
    method: "Baseline values recorded per representative task/config below; suggested reduction targets for Stage 6A/6B to confirm with lead. Targets are ratios/absolute counts measured on the same fixture tasks and 1440×900 light/en unless noted.",
    baseline: Object.fromEntries(REPRESENTATIVE.map((r) => { const m = out.runtime.tasks[r.key].configs["1440x900-light-en"]; return [r.key, { docHeight: m.docHeight, sectionsVisible: m.sectionsVisibleCount, controls: m.controls.total, buttons: m.controls.buttons, primary: m.controls.primary, danger: m.controls.danger, panels: m.panels.count, multiPrimaryPanels: m.panels.multiPrimary.length, headings: m.headings.count, duplicateHeadings: m.headings.duplicateHeadings.length }]; })),
    suggested: {
      defaultTabPageHeightRatio: "≤0.40 of baseline full-page height for each representative task",
      visibleControlsRatioOnDefaultTab: "≤0.35 of baseline visible controls",
      tabs: 4,
      sectionNavItems: "0 (replaced by tablist)",
      visiblePrimaryButtonsOnDefaultTab: "≤1 per panel/tab context",
      confirmDialog: "one shared #consoleConfirmDialog; veto/destructive/P4/P6/P3/Hold all routed through it; positive approval choice remains direct primary",
      collapsedByDefault: ["approval preview", "review note", "handoff details", "SOP full stage list", "evidence assertions detail"],
      duplicateFacts: "phase/pending/goal-version/handoff each ≤2 visible occurrences on default tab",
      terminology: "one term per action en/zh; internal codes not in default-tab user copy",
      overlays: "one modal controller for palette/dock/help/confirm",
      regression: "Stage 1–5 checks adapted, no lost coverage; axe 0 critical/serious/moderate; 102/117 baseline images preserved historically",
    },
  };
} finally {
  await browser.close().catch(() => {});
  await fixture.stop().catch(() => {});
}

const webAtEnd = baselineWebDigest();
const addedAtEnd = webFilesNow().filter((r) => !BASE_WEB_FILES.includes(r));
out.web.auditStartDigest = webAtStart.digest;
out.web.auditEndDigest = webAtEnd.digest;
out.web.addedFilesAtAuditEnd = addedAtEnd;
out.web.stableDuringAudit = webAtStart.digest === WEB_DIGEST && webAtEnd.digest === WEB_DIGEST;
if (!out.web.stableDuringAudit) { console.error(`WARNING: baseline 39-file digest changed during audit: start=${webAtStart.digest} end=${webAtEnd.digest}`); }
fs.writeFileSync(path.join(D, "audit.json"), JSON.stringify(out, null, 2) + "\n");
console.log("audit.json written:", (fs.statSync(path.join(D, "audit.json")).size / 1024).toFixed(1), "KB; screenshots", out.screenshots.length, "sha", sha(path.join(D, "audit.json")).slice(0, 12));
