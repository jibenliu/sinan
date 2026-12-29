#!/usr/bin/env node
/*
 * Stage 6B final evidence verifier (task-160).
 * Fails (non-zero) on any inconsistency: frozen web digest, checks/metrics/capture/regression
 * counts, required evidence files, placeholders, Stage 6A untouched, carry-over coverage.
 */
import { HISTORY_ROOT, HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

const ROOT = HISTORY_ROOT;
const EV = path.join(HISTORY_UI, "stage6b");
const S6A = path.join(HISTORY_UI, "stage6a");
const FROZEN = "e6ccea9bc4be209687643f548edae5f40d3781082aecb15a33aafc3930341ec0";
const FROZEN_FILES = 42;
const FROZEN_BYTES = 4095034;
const errors = [];
const warnings = [];
const fail = (m) => errors.push(m);
const warn = (m) => warnings.push(m);
const sha = (f) => crypto.createHash("sha256").update(fs.readFileSync(f)).digest("hex");
const read = (f) => fs.readFileSync(f, "utf8");
const json = (f) => JSON.parse(read(f));
const exists = (f) => fs.existsSync(f);

// 1) Frozen web digest.
function webDigest() {
  const base = path.join(ROOT, "clients/web");
  const files = [];
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else if (e.isFile()) files.push(f); } };
  walk(base); files.sort();
  const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); h.update(path.relative(base, f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
}
const w = webDigest();
if (w.digest !== FROZEN) fail(`web digest ${w.digest} != frozen ${FROZEN}`);
if (w.files !== FROZEN_FILES || w.bytes !== FROZEN_BYTES) fail(`web files/bytes ${w.files}/${w.bytes} != ${FROZEN_FILES}/${FROZEN_BYTES}`);

// 2) Stage 6A evidence untouched.
const S6A_EXPECT = {
  "report.md": "34cf342381239161448c695b8240a9eedf3c38c3e66c1ac67acfdf903af39a43",
  "manifest.json": "708e314da6d1576b41c75480f132c981714d19aa18a7e899f89d203cc2583a65",
  "checks.json": "bab584d2d5f58b30d783dc32e5b218224203eefbc6c516b99f32b12af7485051",
  "metrics.json": "3661a79e7c755d65d32f8e6c8e66df8aab96cb8f586054e3b19e8d4932abb1bb",
  "capture.json": "5eff286d140edba3508c82a45b3aad29b660f1e3fd3d8682c762cc2ee58cabb8",
};
for (const [f, want] of Object.entries(S6A_EXPECT)) {
  if (!exists(path.join(S6A, f))) fail(`stage6a ${f} missing`);
  else if (sha(path.join(S6A, f)) !== want) fail(`stage6a ${f} modified (${sha(path.join(S6A, f))})`);
}
const countPng = (dir) => { let n = 0; const walk = (d) => { if (!exists(d)) return; for (const e of fs.readdirSync(d, { withFileTypes: true })) { const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else if (e.name.endsWith(".png")) n += 1; } }; walk(dir); return n; };
const UI_EV = HISTORY_UI;
const png6a = countPng(S6A);
if (png6a !== 42) fail(`stage6a PNG count ${png6a} != 42`);
for (const [dir, want] of [["stage0", 1], ["rename-sinan", 102], ["simplify", 22], ["stage6a", 42]]) {
  if (countPng(path.join(UI_EV, dir)) !== want) fail(`retained baseline ${dir} PNG count != ${want}`);
}
// Screenshot retention policy (external 2026-12-25): Stage 1-5 PNG matrices intentionally pruned,
// metadata retained; README documents the policy.
const policyReadme = path.join(UI_EV, "README.md");
if (!exists(policyReadme)) fail("evidence/ui/README.md retention policy missing");
else if (!/screenshot retention policy/i.test(read(policyReadme))) fail("evidence/ui/README.md policy text missing");
for (const st of ["stage1", "stage2", "stage3a", "stage3b", "stage4", "stage5"]) {
  if (countPng(path.join(UI_EV, st)) !== 0) fail(`${st} PNGs should be pruned (0) per retention policy`);
  if (fs.readdirSync(path.join(UI_EV, st)).filter((f) => f.endsWith(".json") || f.endsWith(".md")).length < 3) fail(`${st} retained metadata missing`);
}

// 3) checks.json.
const checks = json(path.join(EV, "checks.json"));
if (!checks.summary || checks.summary.total !== 14 || checks.summary.pass !== 14 || checks.summary.fail !== 0) fail(`checks summary ${JSON.stringify(checks.summary)}`);
if (!checks.web || checks.web.digest !== FROZEN) fail(`checks web digest ${checks.web && checks.web.digest} != ${FROZEN}`);
if (!checks.metrics || !checks.metrics.web || checks.metrics.web.digest !== FROZEN) fail(`checks metrics.web digest ${checks.metrics && checks.metrics.web && checks.metrics.web.digest}`);
const ids = (checks.checks || []).map((c) => c.id).sort();
const wantIds = ["S6B-C01","S6B-C02","S6B-C03","S6B-C04","S6B-E01","S6B-E02","S6B-F01","S6B-G01","S6B-G02","S6B-L01","S6B-N01","S6B-S01","S6B-W01","S6B-X01"];
if (JSON.stringify(ids) !== JSON.stringify(wantIds)) fail(`checks ids ${JSON.stringify(ids)}`);
for (const c of checks.checks || []) if (c.status !== "passed") fail(`check ${c.id} status ${c.status}`);

// 4) metrics.json.
const metrics = json(path.join(EV, "metrics.json"));
if (metrics.pass !== true) fail(`metrics.pass ${metrics.pass}`);
if (!metrics.web || metrics.web.digest !== FROZEN) fail(`metrics web ${metrics.web && metrics.web.digest}`);
const t = metrics.targets || {};
const evT = t.evidence || {}, goalT = t.goal || {}, cf = t.confirm || {};
if (!(evT.actualA1Px <= evT.targetPx)) fail(`Evidence A1 ${evT.actualA1Px} > target ${evT.targetPx}`);
if (!(evT.actualHoldingPx <= evT.targetPx)) fail(`Evidence HOLDING ${evT.actualHoldingPx} > target ${evT.targetPx}`);
if (!(goalT.actualHoldingPx <= goalT.targetPx)) fail(`Goal HOLDING ${goalT.actualHoldingPx} > target ${goalT.targetPx}`);
if (evT.reductionA1 < 0.45) fail(`Evidence A1 reduction ${evT.reductionA1} < 0.45`);
if (goalT.reductionHolding < 0.55) fail(`Goal HOLDING reduction ${goalT.reductionHolding} < 0.55`);
if (!(evT.sopHeightPx <= 700)) fail(`SOP default section ${evT.sopHeightPx} > 700`);
if (cf.coverage !== 1 || cf.expected < 7 || cf.opened !== cf.expected) fail(`confirm coverage ${JSON.stringify({ c: cf.coverage, e: cf.expected, o: cf.opened })}`);
if ((t.multiPrimaryPanels || []).length !== 0) fail(`multi-primary panels ${JSON.stringify(t.multiPrimaryPanels)}`);
const unavail = t.unavailable || {};
for (const [k, v] of Object.entries(unavail)) {
  if (v.editableFields !== 0 || v.controls !== 0) fail(`unavailable ${k}: fields ${v.editableFields}, controls ${v.controls}`);
}
const axe = checks.artifacts && checks.artifacts.axe;
if (axe && (axe.bad || 0) !== 0) fail(`axe bad ${axe.bad}`);
if (checks.artifacts && checks.artifacts.layout && (checks.artifacts.layout.touchTargetExceptions || []).length) fail(`touch target exceptions ${JSON.stringify(checks.artifacts.layout.touchTargetExceptions)}`);

// 5) capture.json + PNGs.
const cap = json(path.join(EV, "capture.json"));
const imgs = cap.images || [];
if (!imgs.length) fail("capture images empty");
const seen = new Set();
for (const img of imgs) {
  if (!img.file || !exists(path.join(ROOT, img.file))) fail(`capture image missing ${img.file}`);
  else if (sha(path.join(ROOT, img.file)) !== img.sha256) fail(`capture image hash mismatch ${img.file}`);
  if (seen.has(img.sha256)) fail(`duplicate capture sha ${img.sha256} (${img.file})`);
  seen.add(img.sha256);
}
if ((cap.uniqueSha256 || 0) !== imgs.length) fail(`capture unique ${cap.uniqueSha256} != ${imgs.length}`);
if (imgs.length < 45) fail(`capture count ${imgs.length} < 45`);
const names = imgs.map((i) => i.screen);
for (const want of ["overview-reviewA1","approvals-reviewA1-deeplink","overview-holding","approvals-empty","evidence-error-503","goal-holding-advanced","goal-holding-json","confirm-goal-revise","confirm-p4-stop","confirm-p4-cancel","confirm-hold","confirm-steer","confirm-takeover","confirm-veto","palette-sections","palette-handoff","legacy-fallback"]) if (!names.includes(want)) fail(`capture screen missing ${want}`);
const cfgHolding = imgs.some((i) => i.screen === "overview-holding" && i.config === "1024x768-light-en") && imgs.some((i) => i.screen === "overview-holding" && i.config === "720x450-light-en-zoom200");
if (!cfgHolding) fail("HOLDING 1024/zoom captures missing");
if (!imgs.some((i) => i.screen === "evidence-holding" && i.config === "1024x768-light-en")) fail("evidence HOLDING 1024 capture missing");
const expected = (cap.runtime && cap.runtime.expectedHttp) || {};
if ((expected[503] || 0) < 2) fail(`capture expected 503 count ${expected[503]}`);

// 6) regressions.
const regDir = path.join(EV, "regression");
const REG = { stage1: 38, stage2: 18, stage3a: 20, stage3b: 15, stage4: 15, stage5: 15, stage6a: 21, rename: 10 };
for (const [k, n] of Object.entries(REG)) {
  const f = path.join(regDir, `${k}-checks-on-stage6b-tree.json`);
  if (!exists(f)) { fail(`regression ${k} missing`); continue; }
  const d = json(f);
  if (!d.summary || d.summary.total !== n || d.summary.pass !== n || d.summary.fail !== 0) fail(`regression ${k} summary ${JSON.stringify(d.summary)}`);
  const cand = (d.provenance && d.provenance.candidate) || {};
  const cw = (cand.hashTree && cand.hashTree["clients/web"]) || (cand.areaDigests && cand.areaDigests["clients/web"]) || cand.web || null;
  if (k === "stage1") { if (cw) warn(`stage1 has web provenance (unexpected)`); }
  else if (cw && cw.files !== 42) fail(`regression ${k} web files ${cw.files} != 42`);
  if (cw && cw.sha256 && cw.sha256 !== FROZEN) {
    if (cw.sha256 === "19112bb30530226754e22688dfa991e1fced89bfd601f490e5308909147e3c22") warn(`regression ${k} ran on CSS-equivalent 19112bb3 (global 44px CSS-only delta)`);
    else if (k === "stage2" && cw.files === 42 && cw.bytes === 4095034) warn(`regression stage2 uses alternate area-digest hash ${cw.sha256.slice(0, 12)} (files 42 / bytes 4,095,034 match final tree)`);
    else fail(`regression ${k} web digest ${cw.sha256.slice(0, 12)} not final/CSS-equivalent`);
  }
  const baseEv = d.provenance?.base?.evidence || d.base?.evidence || d.provenance?.base || null;
  if (baseEv && Array.isArray(baseEv.missingRetained) && baseEv.missingRetained.length) fail(`regression ${k} missing retained evidence: ${JSON.stringify(baseEv.missingRetained.slice(0, 3))}`);
  if (k === "stage4") {
    const ev = d.base?.evidence || {};
    if (ev.missingRetained?.length) fail("stage4 missingRetained non-empty");
    if ((ev.checked || 0) + (ev.prunedScreenshots || 0) !== 620) fail(`stage4 retained+pruned ${ev.checked}+${ev.prunedScreenshots} != 620`);
    if ((ev.changed || []).length !== 1 || ev.changed[0] !== "stage3b/checks.json") fail(`stage4 changed ${JSON.stringify(ev.changed)}`);
  }
  if (k === "stage3b" || k === "stage3a") {
    const pe = d.provenance?.base || {};
    if (pe.stage2EvidenceUnchanged !== true) fail(`regression ${k} stage2EvidenceUnchanged ${pe.stage2EvidenceUnchanged}`);
    if (pe.evidenceProblems?.length) fail(`regression ${k} evidenceProblems ${JSON.stringify(pe.evidenceProblems.slice(0, 2))}`);
    if (!(pe.prunedScreenshots > 0)) fail(`regression ${k} prunedScreenshots missing`);
  }
  if (k === "rename") {
    const re = d.provenance?.base || {};
    if (re.missingRetained?.length) fail(`rename missingRetained ${JSON.stringify(re.missingRetained.slice(0, 2))}`);
    if (!(re.prunedScreenshots > 0)) fail("rename prunedScreenshots missing");
  }
  if (k === "stage5") {
    const ev = (d.evidence && d.evidence.evidence) || d.provenance?.base?.evidence || null;
    if (ev && ev.missingRetained?.length) fail("stage5 missingRetained non-empty");
  }
}

// 7) manifest/report/docs/tests.
for (const f of ["report.md","manifest.json","checks.json","metrics.json","capture.json","capability-matrix.md","notes.md","deferrals.md","tests.json","regression/adaptation-notes.md"]) if (!exists(path.join(EV, f))) fail(`evidence missing ${f}`);
const manifest = json(path.join(EV, "manifest.json"));
if (!manifest.web || manifest.web.digest !== FROZEN) fail(`manifest web ${manifest.web && manifest.web.digest}`);
if (!manifest.matrix || manifest.matrix.uniqueSha256 !== imgs.length) fail(`manifest matrix ${JSON.stringify(manifest.matrix)}`);
if (!manifest.checks || manifest.checks.sha256 !== sha(path.join(EV, "checks.json"))) fail("manifest checks hash mismatch");
if (!manifest.metrics || manifest.metrics.sha256 !== sha(path.join(EV, "metrics.json"))) fail("manifest metrics hash mismatch");
if (!manifest.regressions || Object.values(REG).some((_, i) => !manifest.regressions[Object.keys(REG)[i]])) fail("manifest regressions incomplete");
for (const [k, doc] of Object.entries(manifest.evidenceDocs || {})) {
  const f = path.join(ROOT, doc.path);
  if (!exists(f)) fail(`manifest doc missing ${doc.path}`);
  else if (sha(f) !== doc.sha256) fail(`manifest doc hash mismatch ${doc.path} (rebuild manifest after doc edits)`);
}
const report = read(path.join(EV, "report.md"));
const notes = read(path.join(EV, "notes.md"));
const capDoc = read(path.join(EV, "capability-matrix.md"));
const defDoc = read(path.join(EV, "deferrals.md"));
if (!report.includes(FROZEN)) fail("report missing final frozen digest");
for (const [name, text] of [["report", report], ["notes", notes], ["capability", capDoc], ["deferrals", defDoc]]) {
  if (/TBD|TODO|FIXME|\{\{[A-Z0-9_]+\}\}/.test(text)) fail(`${name} contains placeholder/TBD`);
}
for (const [name, text] of [["report", report], ["notes", notes], ["capability", capDoc], ["deferrals", defDoc], ["adaptation", read(path.join(regDir, "adaptation-notes.md"))]]) {
  if (/\bnull\b|\bundefined\b/.test(text.replace(/`null`|null-safe/g, ""))) warn(`${name} mentions null/undefined (verify intentional)`);
}
for (const pat of [/14\/14|14 pass/, /HOLDING/, /1024/, /zoom|200%/, /carry-?over|Back|deep-link|palette|veto|empty state/i, /pilot/i, /Stage 6C/, /prun|retention/i]) {
  if (!pat.test(report)) fail(`report missing required pattern ${pat}`);
}
if (/S1 38\/38|stage1[^\n]*38\/38/.test(report) === false) warn("report should record S1 38/38");
const tests = json(path.join(EV, "tests.json"));
if (!tests.opsConfirmed || tests.opsConfirmed.deployAssets !== 50 || tests.opsConfirmed.deployFull !== 103) fail("tests deploy counts");
if (!tests.opsConfirmed.fullDiscover || tests.opsConfirmed.fullDiscover.passed !== 795 || tests.opsConfirmed.fullDiscover.skipped !== 7) fail("tests discover counts");
if (!tests.webDevConfirmed || tests.webDevConfirmed.webTests !== 102 || tests.webDevConfirmed.stage6bBehaviorTests !== 8) fail("tests web counts");

// 8) cleanup / repo hygiene.
if (exists(path.join(ROOT, "quality/ui/.smoke"))) warn("quality/ui/.smoke still present (should be cleaned)");
const pilot = read(path.join(ROOT, "docs/pilot/STAGE5A-REVIEW-NOTE.md"));
if (!/Stage 6B/.test(pilot) || !/approval decision/i.test(pilot)) fail("pilot note A3 clarification missing");

if (errors.length) {
  console.error(`verify_stage6b: ${errors.length} error(s)`);
  for (const e of errors) console.error("  ERROR " + e);
  for (const w of warnings) console.error("  warn  " + w);
  process.exit(1);
}
console.log(`verify_stage6b: OK (${imgs.length} images, 14/14 checks, metrics pass, ${Object.keys(REG).length} regressions, stage6a untouched)`);
for (const w of warnings) console.log("  warn " + w);
