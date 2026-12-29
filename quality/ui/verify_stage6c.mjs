#!/usr/bin/env node
/*
 * Stage 6C final evidence verifier (task-163).
 * Fails (non-zero) on any inconsistency: frozen 6C web digest, 16 checks, metrics/closure targets,
 * capture matrix + stable-height alignment, 9 regressions incl. 6B on 6C tree, tests, docs/provenance
 * corrections, preserved 6A/6B/rename/simplify/stage0 evidence, pruned Stage 1-5 policy, cleanup.
 */
import { HISTORY_ROOT, HISTORY_UI } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

const ROOT = HISTORY_ROOT;
const UI_EV = HISTORY_UI;
const EV = path.join(UI_EV, "stage6c");
const errors = [];
const warnings = [];
const fail = (m) => errors.push(m);
const warn = (m) => warnings.push(m);
const sha = (f) => crypto.createHash("sha256").update(fs.readFileSync(f)).digest("hex");
const read = (f) => fs.readFileSync(f, "utf8");
const json = (f) => JSON.parse(read(f));
const exists = (f) => fs.existsSync(f);
const countPng = (dir) => { let n = 0; const walk = (d) => { if (!exists(d)) return; for (const e of fs.readdirSync(d, { withFileTypes: true })) { const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else if (e.name.endsWith(".png")) n += 1; } }; walk(dir); return n; };
const baseline = json(path.join(ROOT, "quality/ui/test_baseline_stage6c.json"));
const s6bMetrics = json(path.join(UI_EV, "stage6b/metrics.json"));

// 1) Frozen 6C web digest (recorded at freeze in baseline + manifest + checks + metrics).
function webDigest() {
  const base = path.join(ROOT, "clients/web");
  const files = [];
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else files.push(f); } };
  walk(base); files.sort();
  const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); h.update(path.relative(base, f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
}
const w = webDigest();
const frozen = baseline.frozenWeb || {};
const FROZEN = frozen.digest;
if (!/^[0-9a-f]{64}$/.test(String(FROZEN || ""))) fail(`baseline.frozenWeb.digest missing/invalid: ${JSON.stringify(frozen)}`);
if (w.digest !== FROZEN) fail(`web digest ${w.digest} != frozen 6C ${FROZEN}`);
if (w.files !== frozen.files || w.bytes !== frozen.bytes) fail(`web files/bytes ${w.files}/${w.bytes} != frozen ${frozen.files}/${frozen.bytes}`);
if (w.digest === s6bMetrics.web?.digest) fail(`frozen 6C digest equals 6B digest ${w.digest} (no 6C web change?)`);
if (baseline.webBaseline?.digest !== s6bMetrics.web?.digest) fail(`baseline 6B digest ${baseline.webBaseline?.digest} != stage6b metrics ${s6bMetrics.web?.digest}`);

// 2) Preserved prior evidence (6A/6B/rename/simplify/stage0 + README policy) untouched.
const LOCKED = {
  "stage6a/report.md": "34cf342381239161448c695b8240a9eedf3c38c3e66c1ac67acfdf903af39a43",
  "stage6a/manifest.json": "708e314da6d1576b41c75480f132c981714d19aa18a7e899f89d203cc2583a65",
  "stage6a/checks.json": "bab584d2d5f58b30d783dc32e5b218224203eefbc6c516b99f32b12af7485051",
  "stage6a/metrics.json": "3661a79e7c755d65d32f8e6c8e66df8aab96cb8f586054e3b19e8d4932abb1bb",
  "stage6a/capture.json": "5eff286d140edba3508c82a45b3aad29b660f1e3fd3d8682c762cc2ee58cabb8",
  "stage6b/report.md": "7b9bac221b753093e262705b608062d69b727f0666b7a7b551a35b5184b01225",
  "stage6b/manifest.json": "91efe1c74953b9df1f36caefc51aafef722502e04f75b70c2d168bd21bd7de8d",
  "stage6b/checks.json": "cfc5a27d6e334abd97ab1fda4730001d528921caeffa294c93eb4679f6e70eb1",
  "stage6b/metrics.json": "dc17f12ecf5c5ff1aa950073fb557c7cc6e6a75f5bca14f39071182b065732cc",
  "stage6b/capture.json": "41926a323ee2c5f4ecb7094cdc53260907ad60c2828f86c817ee4a6173365c56",
  "stage6b/tests.json": "e81528aeef627bd13a1e7cd8b1df1167ad01e53640a8f384fba4a03b23de9c4d",
  "stage6b/capability-matrix.md": "215852fbbb827574e5d1c738533601f656c18154a724882d59064ad0f8b2fc47",
  "stage6b/notes.md": "9ca1264da503e98ad707007705a927cefd25fdccef7387411ceccaa7dfac4e04",
  "stage6b/deferrals.md": "a03eb5e7bed2ee359d9f42bc6f3e8b41bbd567d725b53c0b2d505e207d704863",
  "stage6b/regression/adaptation-notes.md": "386339afb36cea73f10eb5825d787e8a4c545c0b990496bfcd8326d7b4628174",
  "README.md": "707e50c049e8c2902ed7f2c9c2fd24b503b0737407387ed95beb5e72cf0c1582",
};
for (const [rel, want] of Object.entries(LOCKED)) {
  const f = path.join(UI_EV, rel);
  if (!exists(f)) fail(`preserved evidence missing: ${rel}`);
  else if (sha(f) !== want) fail(`preserved evidence modified: ${rel} (${sha(f)})`);
}
for (const [dir, want] of [["stage0", 1], ["rename-sinan", 102], ["simplify", 22], ["stage6a", 42], ["stage6b", 64]]) {
  const n = countPng(path.join(UI_EV, dir));
  if (n !== want) fail(`preserved PNG count ${dir}: ${n} != ${want}`);
}
for (const st of ["stage1", "stage2", "stage3a", "stage3b", "stage4", "stage5"]) {
  if (countPng(path.join(UI_EV, st)) !== 0) fail(`${st} PNGs should stay pruned (0) per evidence/ui/README.md`);
  if (fs.readdirSync(path.join(UI_EV, st)).filter((f) => f.endsWith(".json") || f.endsWith(".md")).length < 3) fail(`${st} retained metadata missing`);
}

// 3) Required 6C evidence files.
const REQUIRED_FILES = ["checks.json", "metrics.json", "capture.json", "tests.json", "manifest.json", "report.md", "capability-matrix.md", "notes.md", "deferrals.md", "regression/adaptation-notes.md"];
for (const rel of REQUIRED_FILES) if (!exists(path.join(EV, rel))) fail(`stage6c evidence missing: ${rel}`);
if (errors.length) { console.log(errors.map((e) => `FAIL ${e}`).join("\n")); process.exit(1); }

// 4) checks.json (16 checks, all passed, 6C artifacts).
const checks = json(path.join(EV, "checks.json"));
const wantIds = ["S6C-F01", "S6C-E01", "S6C-E02", "S6C-N01", "S6C-S01", "S6C-L01", "S6C-X01", "S6C-G01", "S6C-C01", "S6C-C02", "S6C-C03", "S6C-C04", "S6C-C05", "S6C-G02", "S6C-V01", "S6C-W01"].sort();
if (!checks.summary || checks.summary.total !== 16 || checks.summary.pass !== 16 || (checks.summary.fail ?? checks.summary.failed ?? 0) !== 0) fail(`checks summary ${JSON.stringify(checks.summary)}`);
if (checks.web?.digest !== FROZEN) fail(`checks web digest ${checks.web?.digest} != ${FROZEN}`);
if (checks.metrics?.web?.digest !== FROZEN) fail(`checks metrics.web digest ${checks.metrics?.web?.digest}`);
if (JSON.stringify((checks.checks || []).map((c) => c.id).sort()) !== JSON.stringify(wantIds)) fail(`checks ids ${JSON.stringify((checks.checks || []).map((c) => c.id).sort())}`);
for (const c of checks.checks || []) if (c.status !== "passed") fail(`check ${c.id} status ${c.status}`);
const art = checks.artifacts || {};
// P1 (Gate 6B blocker) closure artifacts.
const p1 = art.goal?.holding?.p1 || {};
if (!(p1.applied1?.visible === true && /applied/i.test(p1.applied1?.text || "") && p1.applied1?.staleVisible === false && p1.applied1?.staleAttr === "false" && p1.applied1?.applyDisabled === false && p1.applied1?.diffItems >= 1)) fail(`S6C-G01 P1 after-apply artifacts wrong: ${JSON.stringify(p1.applied1)}`);
if (!(p1.staleAfterEdit?.visible === true && p1.staleAfterEdit?.attr === "true" && p1.staleAfterEdit?.applyDisabled === true && p1.staleAfterEdit?.appliedVisible === false)) fail(`S6C-G01 P1 edit artifacts wrong: ${JSON.stringify(p1.staleAfterEdit)}`);
if (!(p1.recompiled?.staleVisible === false && p1.recompiled?.applyDisabled === false)) fail(`S6C-G01 P1 recompile artifacts wrong: ${JSON.stringify(p1.recompiled)}`);
if (!(p1.applied2?.visible === true && p1.applied2?.staleVisible === false && p1.applied2?.applyDisabled === false)) fail(`S6C-G01 P1 apply-again artifacts wrong: ${JSON.stringify(p1.applied2)}`);
// E01 persistent Q6>1 / Activity-18 mocks.
const evA = art.evidence?.activity || {};
if (!(evA.q6Calls >= 1 && evA.eventCalls >= 1 && evA.activityDefault === 5 && evA.activityAll === 13 && evA.activityTotal === 18 && /Show all \(18\)/.test(evA.activityShowAll || "") && evA.contextDefault === 1 && evA.contextAll === 1 && /Show all \(2\)/.test(evA.contextShowAll || ""))) fail(`S6C-E01 persistent mock artifacts wrong: ${JSON.stringify(evA)}`);
// W01 exact CANCEL body/idem, p6Acceptance final takeover state, decision ledger.
const wl = art.writeLedger || {};
if (!wl.veto?.body || !wl.vetoExpected?.body || JSON.stringify(wl.veto.body) !== JSON.stringify(wl.vetoExpected.body)) fail(`S6C-W01 exact CANCEL body mismatch: ${JSON.stringify({ got: wl.veto, want: wl.vetoExpected })}`);
if (!/^ui-decision:approval-\d+:CANCEL:\d+:\d+$/.test(wl.veto?.idem || "") || wl.veto?.idem !== wl.vetoExpected?.idem) fail(`S6C-W01 exact CANCEL idempotency key mismatch: ${JSON.stringify({ got: wl.veto?.idem, want: wl.vetoExpected?.idem })}`);
if (JSON.stringify(Object.keys(wl.veto?.body || {}).sort()) !== JSON.stringify(["boundDigest", "choice", "expectedApprovalRev", "expectedTaskRev"])) fail(`S6C-W01 CANCEL body keys ${JSON.stringify(Object.keys(wl.veto?.body || {}))}`);
if (!(wl.decisionAccepted === 1 && wl.decisionRejected === 1)) fail(`S6C-W01 decision ledger accepted=${wl.decisionAccepted}/rejected=${wl.decisionRejected}`);
const fin = wl.finalStates || {};
for (const [k, want] of [["p3Holding", "QUEUED"], ["p3Revision", "QUEUED"], ["p3Waiting", "QUEUED"], ["p4Running", "STOPPING"], ["handoffQ6", "HOLDING"], ["holdTask", "HOLDING"], ["p6Acceptance", "QUEUED"]]) {
  const s = fin[k];
  if (!s || s.phase !== want) fail(`S6C-W01 final state ${k}: ${JSON.stringify(s)} (want ${want})`);
}
if (!(fin.p6Acceptance && fin.p6Acceptance.phase === "QUEUED" && fin.p6Acceptance.takeover === false)) fail(`S6C-W01 p6Acceptance strict same-node final state wrong (want QUEUED/takeover:false): ${JSON.stringify(fin.p6Acceptance)}`);
// V01 direct network-retry (2 POSTs each, ERROR, explicit retry only).
const nr = art.networkRetry || {};
for (const k of ["p4", "hold", "steer", "takeover"]) if (!(nr[k]?.posts === 2 && nr[k]?.code === "ERROR" && nr[k]?.retry === 2)) fail(`S6C-V01 network-retry evidence ${k}: ${JSON.stringify(nr[k])}`);
// C05 copy/dup/label closure artifacts.
const cc = art.copyClosure || {};
const staleKeys = ["p4", "p4zh", "hold", "steer", "takeover", "goal"];
for (const k of staleKeys) {
  const e = cc.stale?.[k];
  if (!e || e.posts !== 1) { fail(`S6C-C05 stale run ${k} missing/not 1 POST: ${JSON.stringify(e)}`); continue; }
  if (/approval/i.test(e.error || "")) fail(`S6C-C05 non-approval stale ${k} says approval: ${e.error}`);
  if (k === "p4zh" && /审批/.test(e.error || "")) fail(`S6C-C05 zh stale says 审批: ${e.error}`);
}
if (!/approval/i.test(cc.stale?.veto?.error || "")) fail(`S6C-C05 approval veto stale lacks approval wording: ${JSON.stringify(cc.stale?.veto)}`);
if (!(cc.done?.en?.controlsUnavailable?.length > 5 && cc.done?.en?.details?.exists === true && cc.done?.en?.details?.open === false && cc.done?.zh?.details?.exists === true && !(cc.done?.en?.rawCurrentKeys || []).length && !(cc.done?.en?.rawKeys || []).length)) fail(`S6C-C05 DONE copy artifacts: ${JSON.stringify(cc.done)}`);
if (!(cc.headings?.en?.title?.sr === true && cc.headings?.en?.visible === 0 && cc.headings?.zh?.title?.sr === true && cc.headings?.zh?.visible === 0)) fail(`S6C-C05 Approvals heading artifacts: ${JSON.stringify(cc.headings)}`);
for (const k of ["p4-stop-en", "p4-stop-zh", "steer-en", "steer-zh", "takeover-en", "takeover-zh"]) if (!cc.confirms?.[k]) fail(`S6C-C05 confirm artifact missing: ${k}`);
if (!Array.isArray(cc.advancedLabels) || cc.advancedLabels.length < 3 || cc.advancedLabels.some((a) => !(a.count >= 6) || (a.bad || []).length || a.maxSpanH > 24 || a.scrollW > a.clientW + 1)) fail(`S6C-C05 advanced-label geometry artifacts: ${JSON.stringify(cc.advancedLabels)}`);
// N01 deep-link kind attrs.
const nav = art.navigation?.notes || {};
if (!(nav.deepLinkAttrs?.taskOnly?.kind === "task" && nav.deepLinkAttrs?.taskOnly?.deepLink === "true" && nav.deepLinkAttrs?.approvalDeep?.kind === "approval" && nav.deepLinkAttrs?.approvalDeep?.deepLink === "true")) fail(`S6C-N01 deep-link-kind artifacts: ${JSON.stringify(nav.deepLinkAttrs)}`);

// 5) metrics.json (targets, no regression vs 6B, closure, alignment).
const metrics = json(path.join(EV, "metrics.json"));
if (metrics.pass !== true) fail(`metrics.pass ${metrics.pass}`);
if (metrics.web?.digest !== FROZEN) fail(`metrics web digest ${metrics.web?.digest}`);
if (metrics.baseline?.source !== "docs/planning/AgentConsistency-1.0/evidence/ui/stage6b/metrics.json") fail(`metrics baseline source ${metrics.baseline?.source}`);
const t = metrics.targets || {}, evT = t.evidence || {}, glT = t.goal || {}, cf = t.confirm || {};
if (!(evT.actualA1Px <= evT.targetPx)) fail(`Evidence A1 ${evT.actualA1Px} > target ${evT.targetPx}`);
if (!(evT.actualHoldingPx <= evT.targetPx)) fail(`Evidence HOLDING ${evT.actualHoldingPx} > target ${evT.targetPx}`);
if (!(glT.actualA1Px <= glT.targetPx)) fail(`Goal A1 ${glT.actualA1Px} > target ${glT.targetPx}`);
if (!(glT.actualHoldingPx <= glT.targetPx)) fail(`Goal HOLDING ${glT.actualHoldingPx} > target ${glT.targetPx}`);
const maxReg = baseline.targets.maxHeightRegressionPx ?? 24;
// 6B metrics HOLDING = carol (non-creator) view; 6C metrics = creator alice view (+22px header meta).
const s6bEvA1 = s6bMetrics.targets?.evidence?.actualA1Px, s6bEvH = s6bMetrics.targets?.evidence?.actualHoldingPx, s6bGoalA1 = s6bMetrics.targets?.goal?.actualA1Px, s6bGoalH = s6bMetrics.targets?.goal?.actualHoldingPx;
if (evT.baseline6B_A1Px !== s6bEvA1 || glT.baseline6B_A1Px !== s6bGoalA1) fail(`A1 6B baselines mismatch: ${evT.baseline6B_A1Px}/${glT.baseline6B_A1Px} vs ${s6bEvA1}/${s6bGoalA1}`);
if (evT.baseline6B_HoldingPx !== s6bEvH + 22 || evT.baseline6B_carol_HoldingPx !== undefined && evT.baseline6B_carol_HoldingPx !== s6bEvH) fail(`Evidence HOLDING 6B creator-equivalent baseline mismatch: ${evT.baseline6B_HoldingPx} (expect ${s6bEvH}+22)`);
if (glT.baseline6B_HoldingPx !== s6bGoalH + 22) fail(`Goal HOLDING 6B creator-equivalent baseline mismatch: ${glT.baseline6B_HoldingPx} (expect ${s6bGoalH}+22)`);
if (out_actorViews().alice !== "ok") fail(`actor views missing/mismatch: ${JSON.stringify(t.actorViews)}`);
function out_actorViews() {
  const av = t.actorViews || {};
  const carol = av.carol || {};
  const ok = carol.overviewPx === 907 && carol.goalPx === 2880 && evT.actualHoldingPx === 1970 && glT.actualHoldingPx === 2902;
  return { alice: ok ? "ok" : "bad", carol };
}
for (const [name, act, base] of [["Evidence A1", evT.actualA1Px, evT.baseline6B_A1Px], ["Evidence HOLDING", evT.actualHoldingPx, evT.baseline6B_HoldingPx], ["Goal A1", glT.actualA1Px, glT.baseline6B_A1Px], ["Goal HOLDING", glT.actualHoldingPx, glT.baseline6B_HoldingPx]]) {
  if (!(act <= base + maxReg)) fail(`${name} height regression vs 6B creator-equivalent: ${act} > ${base}+${maxReg}`);
}
if (!(evT.actualHoldingPx === 1970 && glT.actualHoldingPx === 2902)) fail(`creator-view HOLDING heights ${evT.actualHoldingPx}/${glT.actualHoldingPx} != 1970/2902`);
if (!(t.actorViews?.carol?.overviewPx === 907 && t.actorViews?.carol?.goalPx === 2880)) fail(`carol actor view ${JSON.stringify(t.actorViews)} (want overview 907 / goal 2880)`);
if (!(evT.reductionVs6A_A1 >= 0.45) || !(glT.reductionVs6A_Holding >= 0.55)) fail(`6A reductions not met: ${evT.reductionVs6A_A1}/${glT.reductionVs6A_Holding}`);
if (!(evT.sopHeightPx <= 700)) fail(`SOP default section ${evT.sopHeightPx} > 700`);
if (cf.expected < 5 || cf.coverage !== 1 || cf.postsDuringProbes !== 0) fail(`confirm coverage ${JSON.stringify({ e: cf.expected, c: cf.coverage, p: cf.postsDuringProbes })}`);
if (metrics.unavailable && Object.values(metrics.unavailable).some((u) => u.editableFields !== 0 || u.controls !== 0)) fail(`unavailable editable fields/controls: ${JSON.stringify(metrics.unavailable)}`);
if ((t.multiPrimaryPanels || []).length !== 0) fail(`multi-primary panels: ${JSON.stringify(t.multiPrimaryPanels)}`);
const mAssertions = metrics.assertions || [];
if (mAssertions.length < 24 || mAssertions.some((a) => !a.ok)) fail(`metrics assertions ${mAssertions.filter((a) => a.ok).length}/${mAssertions.length} (need >=24, all ok)`);
const mp1 = t.p1 || {};
if (!(mp1.afterApply?.applied === true && mp1.afterApply?.staleVisible === false && mp1.afterApply?.staleAttr === "false" && mp1.afterApply?.applyDisabled === false && mp1.afterApply?.diffItems >= 1 && mp1.afterApply?.preflight >= 1 && mp1.afterApply?.submitDisabled === false)) fail(`metrics P1 afterApply ${JSON.stringify(mp1.afterApply)}`);
if (!(mp1.afterEdit?.staleVisible === true && mp1.afterEdit?.staleAttr === "true" && mp1.afterEdit?.applyDisabled === true && mp1.afterEdit?.applied === false)) fail(`metrics P1 afterEdit ${JSON.stringify(mp1.afterEdit)}`);
if (!(mp1.afterRecompile?.staleVisible === false && mp1.afterRecompile?.applyDisabled === false)) fail(`metrics P1 afterRecompile ${JSON.stringify(mp1.afterRecompile)}`);
if (!(mp1.afterApply2?.applied === true && mp1.afterApply2?.staleVisible === false && mp1.afterApply2?.applyDisabled === false && mp1.afterApply2?.diffItems >= 1)) fail(`metrics P1 afterApply2 ${JSON.stringify(mp1.afterApply2)}`);
if (!(t.q6?.defaultInline === 1 && t.q6?.allRows === 1 && /Show all \(2\)|全部（2）/.test(t.q6?.showAll || ""))) fail(`metrics Q6 closure ${JSON.stringify(t.q6)}`);
if (!(t.activity?.defaultInline === 5 && t.activity?.allRows === 13 && t.activity?.total === 18 && /Show all \(18\)|全部（18）/.test(t.activity?.showAll || ""))) fail(`metrics Activity closure ${JSON.stringify(t.activity)}`);
if (!(t.copy?.done?.phaseVisible === false && t.copy?.done?.unavailableVisible === true && (t.copy?.done?.rawCurrentKeys || []).length === 0 && (t.copy?.done?.rawKeys || []).length === 0)) fail(`metrics DONE copy closure ${JSON.stringify(t.copy?.done)}`);
if (!(t.copy?.approvalsHeading?.titleSr === true && t.copy?.approvalsHeading?.visibleApprovalsHeadings === 0)) fail(`metrics approvals heading closure ${JSON.stringify(t.copy?.approvalsHeading)}`);
if (!(t.copy?.p4Confirm?.controlTextVisible === false && t.copy?.p4Confirm?.consequences >= 2 && t.copy?.p4Confirm?.dupConsequence === false)) fail(`metrics P4 confirm closure ${JSON.stringify(t.copy?.p4Confirm)}`);
if (!Array.isArray(t.alignment?.views) || t.alignment.views.length < 4) fail(`metrics alignment views missing`);

// 6) capture.json: matrix, required screens/configs, unique, stable heights, alignment vs metrics.
const capture = json(path.join(EV, "capture.json"));
const imgs = capture.images || [];
if (imgs.length < 78) fail(`capture images ${imgs.length} < 78`);
const uniqActual = new Set(imgs.map((i) => i.sha256)).size;
if (capture.uniqueSha256 !== uniqActual) fail(`capture uniqueSha256 mismatch (${capture.uniqueSha256} vs ${uniqActual})`);
if (capture.uniqueSha256 < 70) fail(`capture unique images ${capture.uniqueSha256} < 70`);
const dupMap = {}; for (const i of imgs) (dupMap[i.sha256] = dupMap[i.sha256] || []).push(i);
const dupGroups = Object.values(dupMap).filter((g) => g.length > 1);
const dupExtra = imgs.length - uniqActual;
{ const mf0 = json(path.join(EV, "manifest.json")); if (dupGroups.length !== (mf0.capture?.duplicates?.length ?? -1)) fail(`manifest duplicates not disclosed (capture ${dupGroups.length} groups vs manifest ${mf0.capture?.duplicates?.length})`); }
if (imgs.length !== uniqActual + dupExtra) fail(`duplicate accounting wrong`);
const screens = new Set(imgs.map((i) => i.screen));
const reqScreens = ["overview-reviewA1", "overview-holding", "overview-running", "overview-done", "approvals-collapsed", "approvals-expanded", "approvals-empty", "approvals-reviewA1-deeplink", "evidence-sop", "evidence-done-expanded", "evidence-expanded", "evidence-done", "evidence-holding", "evidence-error-503", "evidence-q6-multi", "evidence-q6-multi-expanded", "evidence-activity-all", "evidence-activity-all-expanded", "goal-holding-nl", "goal-current-expanded", "goal-holding-compiled", "goal-p1-stale-after-edit", "goal-holding-advanced", "goal-holding-json", "goal-running-unavailable", "goal-done-unavailable", "confirm-goal-revise", "confirm-p4-stop", "confirm-p4-cancel", "confirm-hold", "confirm-steer", "confirm-takeover", "confirm-veto", "copy-p4-stale-409", "copy-goal-stale-409", "copy-approvals-heading", "copy-done-single-message", "palette-sections", "palette-handoff", "dock-needs", "help-shortcuts", "legacy-fallback"];
for (const s of reqScreens) if (!screens.has(s)) fail(`required capture screen missing: ${s}`);
const cfgs = new Set(imgs.map((i) => i.config));
for (const c of ["1440x900-light-en", "1024x768-light-en", "390x844-dark-zh", "320x700-light-en", "720x450-light-en-zoom200"]) if (!cfgs.has(c)) fail(`capture config missing: ${c}`);
if (countPng(EV) !== imgs.length) fail(`stage6c PNG count ${countPng(EV)} != capture images ${imgs.length}`);
if (imgs.some((i) => i.sha256 && sha(path.join(ROOT, i.file)) !== i.sha256)) fail(`capture image hash mismatch`);
for (const s of ["copy-p4-stale-409", "copy-approvals-heading", "copy-done-single-message"]) if (imgs.filter((i) => i.screen === s).length < 2) fail(`copy screen ${s} should have >=2 captures`);
if (imgs.filter((i) => i.screen === "copy-goal-stale-409").length < 1) fail(`copy-goal-stale-409 capture missing`);
if (imgs.filter((i) => i.screen === "evidence-q6-multi").length < 2 || imgs.filter((i) => i.screen === "evidence-q6-multi-expanded").length < 2) fail(`Q6>1 screens need >=2 captures each`);
if (imgs.filter((i) => i.screen === "evidence-activity-all-expanded").length < 2) fail(`Activity-18 expanded screen needs >=2 captures`);
const capH = (screen, cfg) => imgs.find((i) => i.screen === screen && i.config === cfg)?.docHeight ?? null;
const align = Object.fromEntries((t.alignment?.views || []).map((v) => [`${v.key}/${v.tab}`, v]));
// Alignment on final 6C tree: metrics + capture both creator view → exact match (≤2px).
const pairs = [
  ["Evidence A1 (1440)", capH("evidence-sop", "1440x900-light-en"), align["a1-preview/evidence"]?.stablePx],
  ["Overview A1 (1440)", capH("overview-reviewA1", "1440x900-light-en"), align["a1-preview/overview"]?.stablePx],
  ["Goal HOLDING (1440)", capH("goal-holding-nl", "1440x900-light-en"), align["holding-p3/goal"]?.stablePx],
  ["Overview HOLDING (1440)", capH("overview-holding", "1440x900-light-en"), align["holding-p3/overview"]?.stablePx],
];
for (const [label, cap, met] of pairs) {
  if (cap == null || met == null) { fail(`alignment pair ${label} missing (capture=${cap}, metrics=${met})`); continue; }
  if (Math.abs(cap - met) > 2) fail(`alignment ${label}: capture docHeight ${cap} vs metrics creator-view ${met} (delta ${cap - met})`);
}
const capAlignReport = read(path.join(EV, "report.md"));
if (!/22px/.test(capAlignReport) || !/creator-view header|header meta/i.test(capAlignReport) || !/alice/i.test(capAlignReport) || !/carol/i.test(capAlignReport) || !/132/.test(capAlignReport) || !/110/.test(capAlignReport)) fail(`report does not explain the 22px creator-view header-meta alignment (alice 132 vs carol 110)`);
if (/late-loaded handoff|late loaded handoff/i.test(capAlignReport) && !/not a late-loaded handoff|not a late-loaded/i.test(capAlignReport)) fail(`report still attributes 22px to late-loaded handoff`);
for (const img of imgs) if (typeof img.docHeight !== "number" || img.docHeight < 300) fail(`capture image docHeight invalid: ${img.file}`);

// 7) Regressions on 6C tree (all provenance shapes; S2 alternate area digest documented).
const regFiles = { stage1: "stage1-checks.json", stage2: "stage2-checks.json", stage3a: "stage3a-checks.json", stage3b: "stage3b-checks.json", stage4: "stage4-checks.json", stage5: "stage5-checks.json", stage6a: "stage6a-checks.json", stage6b: "stage6b-checks-on-stage6c-tree.json", rename: "rename-checks.json" };
const regExpect = { stage1: 38, stage2: 18, stage3a: 20, stage3b: 15, stage4: 15, stage5: 15, stage6a: 21, stage6b: 14, rename: 10 };
const regData = {};
for (const [k, n] of Object.entries(regExpect)) {
  const f = path.join(EV, "regression", regFiles[k]);
  if (!exists(f)) { fail(`regression ${k} missing`); continue; }
  const d = json(f); regData[k] = d;
  if (!d.summary || d.summary.total !== n || d.summary.pass !== n || (d.summary.fail || 0) !== 0) fail(`regression ${k} summary ${JSON.stringify(d.summary)}`);
  const cand = (d.provenance && d.provenance.candidate) || {};
  const cw = (cand.hashTree && cand.hashTree["clients/web"]) || (cand.areaDigests && cand.areaDigests["clients/web"]) || cand.web || d.web || null;
  if (k === "stage1") { if (cw) warn(`stage1 has web provenance (unexpected)`); }
  else if (k === "stage6a") { if (cw && cw.sha256 !== FROZEN) warn(`stage6a web provenance ${cw.sha256.slice(0, 12)} (no digest carried in 6A/6B runs)`); }
  else if (cw) {
    if (cw.files !== 43) fail(`regression ${k} web files ${cw.files} != 43`);
    if (cw.sha256 !== FROZEN) {
      if (k === "stage2" && cw.files === 43 && cw.bytes === 4133945) warn(`regression stage2 uses alternate area-digest hash ${cw.sha256.slice(0, 12)} (files 43 / bytes 4,133,945 match frozen 6C tree)`);
      else fail(`regression ${k} web digest ${String(cw.sha256).slice(0, 12)} != frozen 6C ${FROZEN.slice(0, 12)}`);
    }
  }
  const baseEv = d.provenance?.base?.evidence || d.base?.evidence || d.provenance?.base || null;
  if (baseEv && Array.isArray(baseEv.missingRetained) && baseEv.missingRetained.length) fail(`regression ${k} missing retained evidence: ${JSON.stringify(baseEv.missingRetained.slice(0, 3))}`);
  if (k === "stage4") {
    const ev = d.base?.evidence || {};
    if (ev.missingRetained?.length) fail("stage4 missingRetained non-empty");
    if ((ev.checked || 0) + (ev.prunedScreenshots || 0) !== 620) fail(`stage4 retained+pruned ${ev.checked}+${ev.prunedScreenshots} != 620`);
    if ((ev.checked || 0) !== 35 || (ev.prunedScreenshots || 0) !== 585) fail(`stage4 35 metadata / 585 PNGs shape: ${ev.checked}/${ev.prunedScreenshots}`);
    if ((ev.changed || []).length !== 1 || ev.changed[0] !== "stage3b/checks.json") fail(`stage4 changed ${JSON.stringify(ev.changed)}`);
  }
  if (k === "stage3b" || k === "stage3a") {
    const pe = d.provenance?.base || {};
    if (pe.stage2EvidenceUnchanged !== true) fail(`regression ${k} stage2EvidenceUnchanged ${pe.stage2EvidenceUnchanged}`);
    if (pe.evidenceProblems?.length) fail(`regression ${k} evidenceProblems ${JSON.stringify(pe.evidenceProblems.slice(0, 2))}`);
    if (!(pe.prunedScreenshots > 0)) fail(`regression ${k} prunedScreenshots missing`);
    if ((pe.prunedScreenshots || 0) !== 261) fail(`regression ${k} prunedScreenshots ${pe.prunedScreenshots} != 261`);
  }
  if (k === "rename") {
    const re = d.provenance?.base || {};
    if (re.missingRetained?.length) fail(`rename missingRetained ${JSON.stringify(re.missingRetained.slice(0, 2))}`);
    if ((re.prunedScreenshots || 0) !== 882) fail(`rename prunedScreenshots ${re.prunedScreenshots} != 882`);
  }
  if (k === "stage5") {
    const ev = (d.evidence && d.evidence.evidence) || d.provenance?.base?.evidence || null;
    if (ev && ev.missingRetained?.length) fail("stage5 missingRetained non-empty");
  }
}
if (regData.stage2) {
  const c2 = regData.stage2.provenance?.candidate || {};
  const cw2 = (c2.hashTree && c2.hashTree["clients/web"]) || (c2.areaDigests && c2.areaDigests["clients/web"]) || null;
  if (cw2 && cw2.sha256) regData.stage2._altDigest = cw2.sha256;
}
if (!exists(path.join(EV, "regression/adaptation-notes.md"))) fail(`adaptation-notes missing`);
const an = read(path.join(EV, "regression/adaptation-notes.md"));
for (const pat of [/6B/, /consoleConfirmControlText|ConfirmControlText/, /Approvals/, /consoleGoalCurrentDetails|Goal current/, /network/i, /Cancel\/Esc/, /stage6b-checks-on-stage6c-tree/, /no assertions (were )?(removed|dropped)|coverage (was )?retained/i]) if (!pat.test(an)) warn(`adaptation-notes may miss pattern ${pat}`);

// 8) tests.json.
const tests = json(path.join(EV, "tests.json"));
if (tests.summary?.ok !== true) fail(`tests summary.ok ${tests.summary?.ok}`);
if (tests.web?.digest !== FROZEN && tests.webDigest !== FROZEN) fail(`tests web digest missing/!=${FROZEN}`);
const cmds = Object.fromEntries((tests.commands || []).map((c) => [c.name, c]));
const tDiscover = cmds.full_discover || cmds.discover || tests.fullDiscover;
if (!tDiscover || (tDiscover.testsRun ?? tDiscover.ok) === undefined) fail(`tests full_discover missing`);
if (tDiscover && (tDiscover.testsRun !== 797 || tDiscover.skipped !== 7 || tDiscover.failures !== 0 || tDiscover.errors !== 0 || tDiscover.ok !== true)) fail(`tests discover ${JSON.stringify({ run: tDiscover.testsRun, skip: tDiscover.skipped, fail: tDiscover.failures, err: tDiscover.errors, ok: tDiscover.ok })}`);
const webT = cmds.web || tests.webSuite;
if (!webT || webT.testsRun !== 104 || webT.ok !== true) fail(`tests web ${JSON.stringify(webT)}`);
if (!(webT?.suites?.stage6c === 6 || webT?.stage6c === 6 || tests.stage6cBehavior === 6)) fail(`tests stage6c behavior count missing (want 6): ${JSON.stringify(webT?.suites || tests.stage6cBehavior)}`);
for (const [name, run, ok] of [["deploy", 103, true], ["deploy_assets", 50, true], ["scripts", 83, true], ["t42", 48, true], ["demo", 56, true]]) {
  const c = cmds[name];
  if (!c) { fail(`tests command missing: ${name}`); continue; }
  if (c.testsRun !== run || c.ok !== ok) fail(`tests ${name}: run=${c.testsRun} ok=${c.ok} (want ${run}/${ok})`);
}
const testsText = JSON.stringify(tests);
if (!/pre-final|CSS-only|before final|beta/i.test(testsText)) fail(`tests.json wording about pre-final freeze/confirmation missing`);
if (!/final/i.test(testsText)) fail(`tests.json final confirmation wording missing`);

// 9) Docs + provenance corrections.
for (const rel of ["capability-matrix.md", "notes.md", "deferrals.md"]) {
  const f = path.join(EV, rel);
  if (!exists(f)) { fail(`doc missing ${rel}`); continue; }
  const d = read(f);
  if (!/Stage 6C|6C/.test(d)) fail(`${rel} does not mention Stage 6C`);
  if (/TBD|TODO|FIXME|PLACEHOLDER|XXX/.test(d)) fail(`${rel} contains placeholder`);
}
const allDocs = ["capability-matrix.md", "notes.md", "deferrals.md", "regression/adaptation-notes.md", "report.md"].map((r) => ({ r, t: read(path.join(EV, r)) }));
const corpus = allDocs.map((d) => d.t).join("\n");
const docPat = [
  [/supersedes/i, "supersedes chain"],
  [/88b03b6a/, "6A final digest 88b03b6a"],
  [/3,977,988|3977988/, "6A final bytes 3,977,988"],
  [/19112bb3/, "6B intermediate digest 19112bb3"],
  [/605f8b01/, "6B intermediate digest 605f8b01"],
  [/4,094,590|4094590/, "6B intermediate bytes 4,094,590"],
  [/e6ccea9b/, "6B final digest e6ccea9b"],
  [/dd85dd3a/, "S2 alt digest (6B)"],
  [/3c09a0a0/, "S2 alt digest on final 6C tree (alternate area hash)"],
  [/4,095,034|4095034/, "S2 alt bytes"],
  [/L01/, "L01 nuance"],
  [/36px/, "L01 desktop .ac-btn-sm 36px"],
  [/Cancel\/Esc/, "Cancel/Esc"],
  [/585/, "Stage 4 585 pruned PNGs"],
  [/620/, "Stage 4 620 total"],
  [/882/, "882 pruned Stage 1-5 PNGs"],
  [/metadata/, "metadata retained wording"],
  [/6B.*pre-final|pre-final.*CSS-only|CSS-only/i, "tests pre-final wording"],
];
for (const [pat, label] of docPat) if (!pat.test(corpus)) fail(`6C docs missing provenance/correction: ${label}`);
if (/6A final[^.]{0,40}19112bb3|19112bb3[^.]{0,30}6A final/i.test(corpus)) fail(`docs still describe 19112bb3 as 6A final (it is a 6B intermediate)`);
if (!/(duplicate|duplicates|byte-identical|80 unique)/i.test(corpus)) fail(`docs/report do not disclose duplicate capture frames/unique count`);
if ((corpus.match(/Cancel\/Esper/g) || []).length > 0) {
  // Old typo may only appear as a quoted correction; require the corrected form in the same line.
  for (const line of corpus.split("\n").filter((l) => l.includes("Cancel/Esper"))) if (!/Cancel\/Esc/.test(line)) fail(`unqualified Cancel/Esper typo in 6C docs: ${line.slice(0, 120)}`);
}
if (!/0 sub-44|zero sub-44|mobile.*44/i.test(corpus)) fail(`L01 6B imprecision correction missing`);
if (!/imprecise|inaccurate|corrected/i.test(corpus)) fail(`6B imprecision correction wording missing`);
if (!/pilot/i.test(corpus)) warn(`pilot note not found in 6C docs`);
if (!/No assertions (removed|dropped)|no assertions removed|coverage retained|not reduced/i.test(corpus)) warn(`regression coverage note missing`);
const report = read(path.join(EV, "report.md"));
for (const [pat, label] of [[/Stage 6C/, "Stage 6C"], [/16\/16/, "checks 16/16"], [/P1/, "P1"], [/Q6>1|Q6/, "Q6"], [/Activity>5|Activity/, "Activity"], [/CANCEL/, "CANCEL exact"], [/network/i, "network retry"], [/22px|alignment/i, "alignment/22px explanation"], [/creator-view header|header meta/i, "creator-view header explanation"], [/88b03b6a/, "6A final 88b03b6a"], [/4,094,590|4094590/, "6B intermediate bytes"], [/3c09a0a0/, "S2 6C alt digest"], [/b846b1dc/, "final digest"], [/80 unique|unique.*80|duplicate/i, "duplicate/unique disclosure"], [/HOLDING/, "HOLDING"], [/1024/, "1024"], [/zoom/i, "zoom"], [/carry-over/i, "carry-overs"], [/advanced.{0,30}label|label.{0,30}(wrap|mid-word)|mid-word wrap/i, "advanced label wrap fix"], [/workspace fork on this node|Cross-node takeover: workspace bundle relay/i, "takeover re-freeze copy"], [/b846b1dc/, "final 6C digest"], [/pilot/i, "pilot"], [/prun/i, "pruning"], [/regression/i, "regressions"], [/tests/i, "tests"], [/supersedes/i, "supersedes"], [/Cancel\/Esc/, "Cancel/Esc"], [/882/, "882"], [/Stage 4/, "Stage 4"]]) if (!pat.test(report)) fail(`report missing pattern: ${label}`);
if (/TBD|TODO|FIXME|PLACEHOLDER|XXX|\$\{|\bchecks missing\b|\bmissing \(tests\.json\)\b|\[object Object\]/.test(report)) fail(`report contains placeholder/unresolved token`);
if (dupExtra > 0 && !/duplicate frames|Duplicate frames/i.test(report)) fail(`report does not disclose ${dupExtra} duplicate capture frame(s)`);
if (/TBD|TODO|FIXME|PLACEHOLDER|XXX/.test(read(path.join(EV, "manifest.json")))) fail(`manifest contains placeholder`);

// 10) manifest hashes + docs hashes + cleanup.
const manifest = json(path.join(EV, "manifest.json"));
if (manifest.web?.digest !== FROZEN) fail(`manifest web digest ${manifest.web?.digest}`);
if (manifest.web?.files !== w.files || manifest.web?.bytes !== w.bytes) fail(`manifest web files/bytes ${manifest.web?.files}/${manifest.web?.bytes}`);
if (manifest.frozenWeb !== manifest.web?.frozenAt) warn(`manifest frozenWeb ${manifest.frozenWeb} != web.frozenAt ${manifest.web?.frozenAt}`);
if (manifest.checks?.sha256 !== sha(path.join(EV, "checks.json"))) fail(`manifest checks hash mismatch`);
if (manifest.metrics?.sha256 !== sha(path.join(EV, "metrics.json"))) fail(`manifest metrics hash mismatch`);
if (manifest.capture?.sha256 !== sha(path.join(EV, "capture.json"))) fail(`manifest capture hash mismatch`);
if (manifest.tests?.sha256 !== sha(path.join(EV, "tests.json"))) fail(`manifest tests hash mismatch`);
if (manifest.capture?.images !== imgs.length) fail(`manifest capture images mismatch`);
for (const [k, r] of Object.entries(manifest.regressions || {})) { if (!r) fail(`manifest regression ${k} missing`); else if (r.sha256 !== sha(path.join(ROOT, r.path))) fail(`manifest regression ${k} hash mismatch`); }
for (const rel of ["capability-matrix.md", "notes.md", "deferrals.md", "regression/adaptation-notes.md", "tests.json"]) {
  if (!manifest.evidenceDocs?.[rel]) { fail(`manifest evidenceDocs missing ${rel}`); continue; }
  if (manifest.evidenceDocs[rel].sha256 !== sha(path.join(EV, rel))) fail(`manifest evidenceDocs hash mismatch for ${rel}`);
}
if (manifest.priorStagesPreserved?.stage6a?.manifestSha256 !== LOCKED["stage6a/manifest.json"]) fail(`manifest prior stage6a manifest hash mismatch`);
if (manifest.priorStagesPreserved?.stage6b?.manifestSha256 !== LOCKED["stage6b/manifest.json"]) fail(`manifest prior stage6b manifest hash mismatch`);
if (!(manifest.provenanceCorrectionsApplied || []).some((x) => /supersedes/i.test(x))) fail(`manifest provenance corrections missing`);
const smoke = path.join(ROOT, ".smoke");
if (exists(smoke) && fs.readdirSync(smoke).length > 0) fail(`.smoke dir not cleaned: ${fs.readdirSync(smoke).slice(0, 5)}`);


// 11) Report summary.
console.log(`Stage 6C verify: ${errors.length} error(s), ${warnings.length} warning(s)`);
for (const e of errors) console.log(`FAIL ${e}`);
for (const m of warnings) console.log(`WARN ${m}`);
if (errors.length) process.exit(1);
console.log(`OK web=${FROZEN.slice(0, 12)} files=${w.files} bytes=${w.bytes} checks=16/16 capture=${imgs.length}/${capture.uniqueSha256} tests=discover:797/7 web:104 regs=38/18/20/15/15/15/21/14/10`);
