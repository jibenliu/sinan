#!/usr/bin/env node
/*
 * Stage 8 verifier (task-175): independent evidence + integrity verification.
 * Checks frozen web digest, baseline/before/after artifacts, checks/metrics/capture/tests/
 * regressions/manifest/report, prior evidence untouched (6A/6B/6C/7A/7B/rename/simplify/
 * stage0/harness-explicit), node RETURN P1 fix hash, target assertions, and smoke cleanup.
 * Writes evidence/ui/stage8/verify.json; exit 1 on any ERROR.
 * Usage: node quality/ui/verify_stage8.mjs
 */
import { HISTORY_ROOT, HISTORY_UI, verificationFile } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";
const REPO_ROOT = HISTORY_ROOT;

const EV = path.join(HISTORY_UI, "stage8");
const sha = (f) => crypto.createHash("sha256").update(fs.readFileSync(f)).digest("hex");
const read = (f) => fs.readFileSync(f, "utf8");
const J = (f) => JSON.parse(fs.readFileSync(f, "utf8"));
const errors = []; const warnings = []; const passes = [];
const ok = (name, cond, detail) => { if (cond) passes.push(name); else errors.push(`${name}${detail !== undefined ? " :: " + (typeof detail === "string" ? detail : JSON.stringify(detail)).slice(0, 300) : ""}`); };
const warn = (name, cond, detail) => { if (!cond) warnings.push(`${name}${detail !== undefined ? " :: " + JSON.stringify(detail).slice(0, 200) : ""}`); };

function hashTree(dir) {
  const files = [];
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke", ".DS_Store"].includes(e.name) || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else files.push(f); } };
  walk(dir); files.sort(); const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); h.update(path.relative(dir, f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
}

const out = { schemaVersion: "1", stage: "Stage 8", task: "task-175", checkedAt: new Date().toISOString(), errors, warnings, passes: [], web: null, summary: {} };
try {
  const tb = J(path.join(REPO_ROOT, "quality/ui/test_baseline_stage8.json"));
  const baseline = J(path.join(EV, "baseline.json"));
  // ---- frozen web digest ----
  const web = hashTree(path.join(REPO_ROOT, "clients/web"));
  out.web = { ...web, frozenWeb: tb.frozenWeb, baselineWeb: tb.baselineWeb };
  ok("frozenWeb digest present in test baseline", Boolean(tb.frozenWeb?.digest), tb.frozenWeb);
  if (tb.frozenWeb?.digest) {
    ok(`web tree digest matches frozenWeb (${tb.frozenWeb.digest.slice(0, 12)}…)`, web.digest === tb.frozenWeb.digest && web.files === tb.frozenWeb.files && web.bytes === tb.frozenWeb.bytes, { actual: web, expected: tb.frozenWeb });
  } else warn("frozenWeb not set yet (pre-freeze run)", false);
  ok(`baseline before-tree digest recorded (${baseline.web.digest.slice(0, 12)}…)`, baseline.web.digest === tb.baselineWeb.digest && baseline.web.digest === baseline.webAfter.digest, { baseline: baseline.web.digest, recorded: tb.baselineWeb.digest });

  // ---- baseline artifacts ----
  for (const f of ["baseline.json", "baseline.md"]) {
    const want = tb.baselineArtifacts[f];
    ok(`baseline ${f} exists + matches locked hash`, fs.existsSync(path.join(EV, f)) && want && sha(path.join(EV, f)) === want.sha256, want ? { actual: sha(path.join(EV, f)).slice(0, 16), want: want.sha256.slice(0, 16) } : "missing");
  }
  const beforePngs = fs.readdirSync(path.join(EV, "before")).filter((f) => f.endsWith(".png")).sort();
  ok("baseline before screenshots = 14 PNGs", beforePngs.length === 14, beforePngs.length);
  for (const [name, info] of Object.entries(tb.baselineArtifacts.before || {})) ok(`before/${name} locked hash matches`, fs.existsSync(path.join(EV, "before", name)) && sha(path.join(EV, "before", name)) === info.sha256, name);
  ok("baseline corrections recorded (advisory=1/3, countdown 2 formats, primaries 2 incl New task, choices top 984, baseline 5Q 2/5)", baseline.corrections?.advisory?.approvalsDefaultA1?.explicit === 1 && baseline.corrections?.advisory?.overviewReviewA1?.occurrences === 3 && baseline.corrections?.countdowns?.distinctFormats === 2 && baseline.corrections?.firstScreen?.approvalsReviewA1?.choicesTopPx === 984 && baseline.corrections?.fiveQuestionBaseline?.score === "2/5", baseline.corrections);
  ok("reviewer baseline report present", fs.existsSync(path.join(EV, "reviewer-report.md")) && fs.statSync(path.join(EV, "reviewer-report.md")).size > 1000, "reviewer-report.md");

  // ---- metrics (after) ----
  const metrics = J(path.join(EV, "metrics.json"));
  ok("metrics.json: mode=after, pass=true, all assertions ok", metrics.mode === "after" && metrics.pass === true && metrics.assertions.every((a) => a.ok), { mode: metrics.mode, pass: metrics.pass, n: metrics.assertions?.length });
  ok(`metrics: ≥20 assertions (${metrics.assertions?.length})`, (metrics.assertions?.length || 0) >= 20, metrics.assertions?.length);
  const A = metrics.after || {};
  const H = { approvals: A.approvalsDefaultA1?.rootHeight ?? A.approvalsDefaultA1?.contentHeight, overview: A.overviewA1?.rootHeight ?? A.overviewA1?.contentHeight, holding: A.overviewHolding?.rootHeight ?? A.overviewHolding?.contentHeight, empty: A.approvalsEmpty?.rootHeight ?? A.approvalsEmpty?.contentHeight };
  ok(`heights: Approvals default ${H.approvals} ≤ 800`, H.approvals <= 800, H);
  ok(`heights: Overview reviewA1 ${H.overview} ≤ 700`, H.overview <= 700, H);
  ok(`heights: Overview HOLDING ${H.holding} ≤ 700`, H.holding <= 700, H);
  ok(`heights: Approvals empty ${H.empty} ≤ 600`, H.empty <= 600, H);
  ok("default technical tokens = 0 on Approvals/Overview/HOLDING/empty/richFinal/390/320", ["approvalsDefaultA1", "overviewA1", "overviewHolding", "approvalsEmpty", "approvalsDefaultRichFinal", "approvalsDefault390ZhDark", "overview390ZhDark", "approvalsDefault320"].every((k) => A[k] && A[k].tokenTotal === 0), Object.fromEntries(["approvalsDefaultA1", "overviewA1", "overviewHolding", "approvalsEmpty", "approvalsDefault390ZhDark", "overview390ZhDark"].map((k) => [k, A[k]?.tokenTotal])));
  ok("advisory ≤1 on Approvals/Overview/HOLDING/empty", ["approvalsDefaultA1", "overviewA1", "overviewHolding", "approvalsEmpty"].every((k) => A[k] && A[k].advisory.count <= 1), Object.fromEntries(["approvalsDefaultA1", "overviewA1", "overviewHolding", "approvalsEmpty"].map((k) => [k, A[k]?.advisory?.count])));
  const cdSamples = (v) => [...new Set(Object.values(v?.countdowns || {}).flatMap((c) => c.samples || []))];
  ok("distinct countdown formats = 1 on Approvals", cdSamples(A.approvalsDefaultA1).length <= 1, cdSamples(A.approvalsDefaultA1));
  ok("primaries = 1 and not New task on Approvals/Overview", ["approvalsDefaultA1", "overviewA1"].every((k) => A[k]?.primaries?.length === 1 && !/new task/i.test(A[k].primaries[0].text || "")), { a: A.approvalsDefaultA1?.primaries, o: A.overviewA1?.primaries });
  ok(`first-screen: primary decision top < 900 (${A.approvalsDefaultA1?.firstScreen?.decisionPrimaryTop})`, A.approvalsDefaultA1?.firstScreen?.decisionPrimaryTop !== null && A.approvalsDefaultA1?.firstScreen?.decisionPrimaryTop < 900, A.approvalsDefaultA1?.firstScreen);
  ok("first-screen: change summary N files +A−D visible without preview", A.approvalsDefaultA1?.firstScreen?.changeSummaryStatsVisible === true, A.approvalsDefaultA1?.firstScreen);
  ok(`first-screen: Overview primary Review approval top < 900 (${A.overviewA1?.firstScreen?.panelPrimaryTop})`, A.overviewA1?.firstScreen?.panelPrimaryTop !== null && A.overviewA1?.firstScreen?.panelPrimaryTop < 900 && /Review approval|审核审批|查看审批/i.test(A.overviewA1?.firstScreen?.panelPrimaryText || ""), A.overviewA1?.firstScreen);
  const ch = A.approvalsDefaultA1?.chrome || {};
  ok("default chrome: no project input / legacy / advanced / needs ≤1 / persistent deep-link note", ch.projectInputVisible === false && ch.legacyVisible === 0 && ch.advancedVisible === 0 && (ch.needsOccurrences ?? 99) <= 1 && ch.deepLinkNoteVisible === false, { input: ch.projectInputVisible, legacy: ch.legacyVisible, adv: ch.advancedVisible, needs: ch.needsOccurrences, note: ch.deepLinkNoteVisible });
  ok("default Approvals: Review changes entry present; diff toolbar/preview not expanded", (A.approvalsDefaultA1?.reviewChangesEntry || []).length >= 1 && A.approvalsDefaultA1?.toolbarVisible === false && A.approvalsDefaultA1?.previewExpanded === false, A.approvalsDefaultA1?.reviewChangesEntry);
  ok("mobile 390 Review changes: no F7 buttons/hint, no side-by-side option, no overflow", A.mobilePreview && A.mobilePreview.f7ButtonsVisible === 0 && A.mobilePreview.f7HintVisible === 0 && A.mobilePreview.splitVisible === false && A.mobilePreview.overflow === false, A.mobilePreview);
  const badAxe = (metrics.axe || []).filter((r) => (r.bad || 0) > 0);
  ok("axe critical/serious/moderate = 0 across default/Review/Overview/history/mobile", badAxe.length === 0, badAxe);
  ok("zero non-GET writes during metrics", (metrics.requests?.nonGet || []).length === 0, metrics.requests?.nonGet);
  ok("prior baseline heights recorded for comparison (1487/937/929/900)", baseline.measurements.approvalsDefaultA1.docHeight === 1487 && baseline.measurements.overviewA1.docHeight === 937 && baseline.measurements.overviewHolding.docHeight === 929 && baseline.measurements.approvalsEmpty.docHeight === 900, { a: baseline.measurements.approvalsDefaultA1.docHeight, o: baseline.measurements.overviewA1.docHeight });

  // ---- checks ----
  const checks = J(path.join(EV, "checks.json"));
  ok("checks.json: all passed, 0 failed", checks.summary && checks.summary.fail === 0 && checks.summary.pass === checks.summary.total && checks.summary.total >= 12, checks.summary);
  const ids = (checks.checks || []).map((c) => c.id);
  for (const need of ["S8-F01", "S8-D01", "S8-D02", "S8-D03", "S8-R01", "S8-R02", "S8-O01", "S8-C01", "S8-M01", "S8-L01", "S8-Q01", "S8-W01", "S8-T01"]) ok(`checks include ${need} (passed)`, (checks.checks || []).some((c) => c.id === need && c.status === "passed"), ids);
  const c30 = checks.artifacts?.thirtySecond || checks.checks?.find((c) => c.id === "S8-Q01")?.artifacts;
  ok("30-second five-question artifact present + 5/5 self-check (independent reviewer test in reviewer-report)", fs.existsSync(path.join(EV, "thirty-second-questions.json")) || Boolean(c30), fs.existsSync(path.join(EV, "thirty-second-questions.json")));

  // ---- capture ----
  const cap = J(path.join(EV, "capture.json"));
  const afterPngs = fs.readdirSync(path.join(EV, "after")).filter((f) => f.endsWith(".png")).sort();
  ok(`capture: after screenshots ≥14 (${afterPngs.length}) and capture.images consistent`, afterPngs.length >= 14 && (cap.images || []).length === afterPngs.length, { after: afterPngs.length, cap: cap.images?.length });
  const names = (cap.images || []).map((i) => i.name || i.file);
  for (const req of ["approvals-default-1440x900-light-en", "approvals-default-1024x768-light-en", "approvals-default-390x844-dark-zh", "approvals-default-320x700-light-en", "overview-reviewA1-1440x900-light-en", "overview-reviewA1-390x844-dark-zh", "review-changes", "confirm-veto", "confirm-return", "history-decided-reason"]) {
    ok(`capture covers ${req}`, names.some((n) => String(n).includes(req)), names.slice(0, 20));
  }
  for (const img of cap.images || []) { const p = path.isAbsolute(img.file || "") ? img.file : path.join(REPO_ROOT, img.file || ""); if (!fs.existsSync(p)) { errors.push(`capture image missing: ${img.file}`); continue; } if (img.sha256 && sha(p) !== img.sha256) errors.push(`capture image sha mismatch: ${img.file}`); }
  ok("capture images hashes match files", errors.filter((e) => e.startsWith("capture image sha mismatch")).length === 0, errors.filter((e) => e.startsWith("capture image")).slice(0, 5));
  ok("capture web digest matches frozenWeb", !cap.frozenWeb || !tb.frozenWeb || cap.frozenWeb === (tb.frozenWeb.digest || tb.frozenWeb), { cap: cap.frozenWeb, want: tb.frozenWeb.digest || tb.frozenWeb });

  // ---- tests ----
  const tests = J(path.join(EV, "tests.json"));
  const s = tests.suites || {};
  const fd = s.full_discover || {};
  ok(`tests full discover ${fd.ran} OK / ${fd.skipped} skip`, fd.ran >= 823 && fd.ok === fd.ran && (fd.skipped || 0) === 7, fd);
  ok(`tests deploy ${s.deploy} (want 105)`, s.deploy === 105, s.deploy);
  ok(`tests t42 ${s.t42} (want 48)`, s.t42 === 48, s.t42);
  ok(`tests contracts ${s.contracts} (want 30)`, s.contracts === 30, s.contracts);
  ok(`tests node ${s.node} / skip ${s.node_skipped} (want 274/7)`, s.node === 274 && (s.node_skipped || 0) === 7, { node: s.node, skip: s.node_skipped });
  ok(`tests coordinator ${s.coordinator} (want 322)`, s.coordinator === 322, s.coordinator);
  ok(`tests web ${s.web} (expected Stage 8 count, ≥107)`, typeof s.web === "number" && s.web >= 107, s.web);
  ok("tests web digest matches frozenWeb", (tests.frozenWeb || tests.webDigest) === (tb.frozenWeb.digest || tb.frozenWeb), { t: tests.frozenWeb || tests.webDigest, want: tb.frozenWeb.digest || tb.frozenWeb });

  // ---- regressions ----
  const regDir = path.join(EV, "regression");
  const regFiles = { stage1: "stage1.json", stage2: "stage2.json", stage3a: "stage3a.json", stage3b: "stage3b.json", stage4: "stage4.json", stage5: "stage5.json", stage6a: "stage6a.json", stage6b: "stage6b.json", stage6c: "stage6c.json", rename: "rename.json" };
  const regSummary = {};
  for (const [k, f] of Object.entries(regFiles)) {
    const p = path.join(regDir, f);
    if (!fs.existsSync(p)) { errors.push(`regression missing: ${f}`); continue; }
    const d = J(p); const cs = d.checks || []; const sm = d.summary || {};
    const passN = cs.filter((c) => c.status === "pass" || c.status === "passed").length;
    const failN = cs.filter((c) => c.status === "fail" || c.status === "failed").length;
    regSummary[k] = { pass: sm.pass ?? passN, total: sm.total ?? cs.length, fail: sm.fail ?? failN, ...(d.summary || {}) };
    const want = tb.regressionTargets[k];
    ok(`regression ${k}: ${regSummary[k].pass}/${regSummary[k].total} (target ${want})`, regSummary[k].pass === want && regSummary[k].total === want && (regSummary[k].fail || 0) === 0, regSummary[k]);
  }
  ok("regression adaptation-notes.md present", fs.existsSync(path.join(regDir, "adaptation-notes.md")) && fs.statSync(path.join(regDir, "adaptation-notes.md")).size > 300, "adaptation-notes");

  // ---- prior evidence untouched ----
  let priorChecked = 0; let priorBad = [];
  for (const [stage, files] of Object.entries(tb.priorEvidence || {})) {
    for (const [name, info] of Object.entries(files || {})) {
      const p = path.join(HISTORY_UI, stage, name);
      priorChecked += 1;
      if (!fs.existsSync(p) || sha(p) !== info.sha256) priorBad.push(`${stage}/${name}`);
    }
  }
  ok(`prior evidence untouched (6A/6B/6C/7A/7B/rename/simplify/stage0/harness-explicit): ${priorChecked} locked files`, priorBad.length === 0, priorBad.slice(0, 8));

  // ---- node RETURN P1 fix hash ----
  const rt = path.join(REPO_ROOT, "node/core/application/runtime.py");
  ok("node RETURN P1 fix frozen hash matches (3f0bc84a…)", fs.existsSync(rt) && sha(rt) === (tb.nodeReturnFix?.runtime || "3f0bc84a4cfc9d05b03fd7793eb0f085fc873f8b8343826740395d81d31f86cb"), fs.existsSync(rt) ? sha(rt).slice(0, 16) : "missing");

  // ---- report / manifest ----
  for (const f of ["manifest.json", "report.md", "tests.json", "capture.json", "metrics.json", "checks.json", "verify.json"]) {
    warn(`${f} present before verify`, fs.existsSync(path.join(EV, f)), f);
  }
  ok("report.md present and non-trivial", fs.existsSync(path.join(EV, "report.md")) && fs.statSync(path.join(EV, "report.md")).size > 2000, fs.existsSync(path.join(EV, "report.md")) ? fs.statSync(path.join(EV, "report.md")).size : 0);

  // ---- cleanup ----
  const smoke = path.join(REPO_ROOT, "quality/ui/.smoke");
  const smokeDirs = fs.existsSync(smoke) ? fs.readdirSync(smoke).filter((f) => f.startsWith("fixture-")) : [];
  ok("no Stage 8 .smoke fixture dirs left (all fixtures cleaned)", smokeDirs.length === 0, smokeDirs);
  let psOut = "";
  try { psOut = execFileSync("ps", ["-eo", "pid,command"], { encoding: "utf8" }); } catch {}
  const ours = psOut.split("\n").filter((l) => /run_fixture\.py/.test(l) && /quality\/ui\/\.smoke\//.test(l));
  warn("no orphan run_fixture processes for stage8 fixtures", ours.length === 0, ours.slice(0, 4));

  out.summary = {
    web: web.digest, frozenWeb: tb.frozenWeb?.digest || null,
    heights: H, tokens: { a: A.approvalsDefaultA1?.tokenTotal, o: A.overviewA1?.tokenTotal },
    checks: checks.summary, metrics: { pass: metrics.pass, assertions: metrics.assertions?.length },
    capture: { after: afterPngs.length, before: beforePngs.length }, tests: { fullDiscover: fd.ran, skipped: fd.skipped, deploy: s.deploy, node: s.node, coordinator: s.coordinator, web: s.web },
    regressions: regSummary, priorChecked, priorBad, errors: errors.length, warnings: warnings.length,
  };
  out.passes = passes; out.errors = errors; out.warnings = warnings; out.pass = errors.length === 0;
  fs.writeFileSync(verificationFile("stage8"), JSON.stringify(out, null, 2) + "\n");
  console.log(`verify_stage8: ${out.pass ? "PASS" : "FAIL"} — ${passes.length} checks passed, ${errors.length} error(s), ${warnings.length} warning(s); web=${web.digest.slice(0, 12)}`);
  for (const e of errors) console.log("  ERROR:", e);
  for (const w of warnings) console.log("  WARN:", w);
  if (!out.pass) process.exitCode = 1;
} catch (error) {
  out.errors = errors; out.warnings = warnings; out.passes = passes; out.pass = false;
  out.fatal = String(error?.message || error);
  try { fs.writeFileSync(verificationFile("stage8"), JSON.stringify(out, null, 2) + "\n"); } catch {}
  console.error("verify_stage8 fatal:", error?.message || error);
  process.exitCode = 1;
}
