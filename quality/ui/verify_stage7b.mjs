#!/usr/bin/env node
/* Stage 7B final evidence verifier (A3 reason visibility/delivery + Web 7B-UI; frozen web f726361f…). */
import { HISTORY_ROOT, HISTORY_UI, verificationFile } from "./lib/history.mjs";
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
const ROOT = HISTORY_ROOT;
const UI_EV = HISTORY_UI;
const EV = path.join(UI_EV, "stage7b");
const FROZEN = "f726361f1a503f8b6af58dd2e190a4f56fcff975dd22f3cfbeb5f645afc05260";
const errors = [], warnings = [];
const fail = (m) => errors.push(m);
const sha = (f) => crypto.createHash("sha256").update(fs.readFileSync(f)).digest("hex");
const read = (f) => fs.readFileSync(f, "utf8");
const json = (f) => JSON.parse(read(f));
const exists = (f) => fs.existsSync(f);
const pngCount = (d) => { let n = 0; const walk = (x) => { if (!exists(x)) return; for (const e of fs.readdirSync(x, { withFileTypes: true })) { const f = path.join(x, e.name); if (e.isDirectory()) walk(f); else if (e.name.endsWith(".png")) n += 1; } }; walk(d); return n; };
function webDigest() {
  const base = path.join(ROOT, "clients/web"); const files = [];
  const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { if (["node_modules", "__pycache__", ".smoke"].includes(e.name)) continue; if (e.name === ".DS_Store" || e.name.endsWith(".pyc")) continue; const f = path.join(d, e.name); if (e.isDirectory()) walk(f); else files.push(f); } };
  walk(base); files.sort(); const h = crypto.createHash("sha256"); let bytes = 0;
  for (const f of files) { const data = fs.readFileSync(f); h.update(path.relative(base, f)); h.update("\0"); h.update(data); h.update("\0"); bytes += data.length; }
  return { digest: h.digest("hex"), files: files.length, bytes };
}
const p = (rel) => path.join(EV, rel);
const required = ["checks.json", "capture.json", "tests.json", "manifest.json", "report.md", "regression/adaptation-notes.md"];
for (const r of required) if (!exists(p(r))) fail(`missing evidence file ${r}`);
const regReq = ["stage1","stage2","stage3a","stage3b","stage4","stage5","stage6a","stage6b","stage6c","rename"];
for (const r of regReq) if (!exists(p(`regression/${r}.json`))) fail(`missing 7B regression ${r}.json`);
if (errors.length) { console.log(errors.map((e) => "FAIL " + e).join("\n")); process.exit(1); }
const w = webDigest(), m = json(p("manifest.json")), c = json(p("checks.json")), cap = json(p("capture.json")), t = json(p("tests.json"));
if (w.digest !== FROZEN) fail(`web digest ${w.digest} != frozen ${FROZEN}`);
if (m.frozenWeb !== FROZEN || m.web?.digest !== FROZEN) fail(`manifest frozenWeb/web digest mismatch`);
if (m.checks?.sha256 !== sha(p("checks.json"))) fail("manifest checks sha mismatch");
if (m.capture?.sha256 !== sha(p("capture.json"))) fail("manifest capture sha mismatch");
if (m.tests?.sha256 !== sha(p("tests.json"))) fail("manifest tests sha mismatch");
const ids = (c.checks || []).map((x) => x.id).sort();
if (JSON.stringify(ids) !== JSON.stringify(["S7B-B01","S7B-B02","S7B-B03","S7B-B04","S7B-B05","S7B-B06","S7B-W01"])) fail(`checks ids ${JSON.stringify(ids)}`);
if (!c.summary || c.summary.total !== 7 || c.summary.pass !== 7 || c.summary.fail !== 0) fail(`checks summary ${JSON.stringify(c.summary)}`);
if (c.web?.digest !== FROZEN) fail(`checks web digest ${c.web?.digest}`);
if (!c.runMode || !/fresh/.test(c.runMode)) fail("checks runMode missing");
const imgs = cap.images || [];
if (imgs.length !== 14 || cap.uniqueSha256 !== 14) fail(`capture images ${imgs.length} unique ${cap.uniqueSha256}`);
if (pngCount(EV) !== 14) fail(`PNG count ${pngCount(EV)} != 14`);
for (const img of imgs) { const f = path.join(ROOT, img.file); if (!exists(f)) fail(`capture image missing ${img.file}`); else if (img.sha256 && sha(f) !== img.sha256) fail(`capture image sha mismatch ${img.file}`); }
if (!t.suites || t.suites.full_discover?.ok !== 823 || t.suites.full_discover?.skipped !== 7) fail(`tests full_discover ${JSON.stringify(t.suites?.full_discover)}`);
for (const [k, n] of [["deploy",105],["t42",48],["contracts",30],["node",274],["coordinator",322],["web",107]]) if (t.suites?.[k] !== n) fail(`tests ${k} ${t.suites?.[k]} != ${n}`);
if (t.suites?.focused_7b?.ran !== 62 || t.suites?.focused_7b?.ok !== 62) fail(`focused_7b ${JSON.stringify(t.suites?.focused_7b)}`);
const nr = m.nodeReturnFix || {};
for (const [rel, key] of [["node/core/application/runtime.py","runtime"],["node/tests/test_approval_reason_guidance.py","test"]]) {
  const f = path.join(ROOT, rel); const want = nr[key]?.sha256;
  if (!exists(f) || !want || sha(f) !== want) fail(`nodeReturnFix ${key} hash mismatch (${want})`);
}
const want = { stage1: 38, stage2: 18, stage3a: 20, stage3b: 15, stage4: 15, stage5: 15, stage6a: 21, stage6b: 14, stage6c: 16, rename: 10 };
for (const [k, n] of Object.entries(want)) {
  const f = p(`regression/${k}.json`); if (!exists(f)) { fail(`regression ${k} missing`); continue; }
  const d = json(f), s = d.summary || {};
  if (s.total !== n || s.pass !== n || (s.fail ?? 0) !== 0) fail(`regression ${k} summary ${JSON.stringify(s)} (want ${n}/${n})`);
  const manifestReg = m.regressions?.[k];
  if (manifestReg && manifestReg.sha256 !== sha(f)) fail(`regression ${k} manifest sha mismatch`);
}
const report = read(p("report.md"));
for (const bad of ["TBD", "`missing`", "S5, S6A, S6B"]) if (report.includes(bad)) fail(`report still contains placeholder "${bad}"`);
for (const [rel, wantHash] of [["stage6a/manifest.json","708e314da6d1576b41c75480f132c981714d19aa18a7e899f89d203cc2583a65"],["stage6b/manifest.json","91efe1c74953b9df1f36caefc51aafef722502e04f75b70c2d168bd21bd7de8d"],["stage6c/manifest.json","13a513aad321d3848604eedd7d61bad78b0e95f3f3be3dcadfbfa51e09f7cb28"]]) {
  const f = path.join(UI_EV, rel); if (!exists(f) || sha(f) !== wantHash) fail(`prior evidence modified/missing ${rel}`);
}
if (fs.readdirSync(path.join(ROOT, "quality/ui")).some((x) => x === ".smoke")) fail("quality/ui/.smoke not cleaned");
const out = { schemaVersion: "1", stage: "Stage 7B", checkedAt: new Date().toISOString(), web: w, checks: c.summary, capture: { images: imgs.length, unique: cap.uniqueSha256 }, tests: t.suites, nodeReturnFix: { runtime: nr.runtime?.sha256, test: nr.test?.sha256 }, regressions: Object.fromEntries(Object.entries(want).map(([k,n]) => [k, `${m.regressions?.[k]?.summary?.pass ?? "?"}/${m.regressions?.[k]?.summary?.total ?? "?"}`])), errors, warnings, pass: errors.length === 0 };
fs.writeFileSync(verificationFile("stage7b"), JSON.stringify(out, null, 2) + "\n");
console.log(JSON.stringify(out, null, 2));
console.log(errors.length ? `VERIFY FAILED (${errors.length})` : "VERIFY PASSED");
process.exit(errors.length ? 1 : 0);
