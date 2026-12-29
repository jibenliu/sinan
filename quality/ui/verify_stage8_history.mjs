#!/usr/bin/env node
// Validate the historical release independently of the current browser checks.
// Read blobs in memory so private historical files never enter the working tree.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const cwd = fileURLToPath(new URL("../../", import.meta.url));
const commit = "9bfac386820d00501f4e71389a8fa69d9ff8ae84";
const ui = "docs/planning/AgentConsistency-1.0/evidence/ui";
const tb = JSON.parse(readFileSync(new URL("./test_baseline_stage8.json", import.meta.url), "utf8"));
const git = (...args) => execFileSync("git", args, { cwd, maxBuffer: 32 * 1024 * 1024, timeout: 15000 });
function verify(file, expected) {
  const bytes = git("cat-file", "blob", `${commit}:${file}`);
  assert.equal(createHash("sha256").update(bytes).digest("hex"), expected, file);
  return bytes;
}

const prior = Object.entries(tb.priorEvidence).flatMap(([stage, files]) =>
  Object.entries(files).map(([name, info]) => [`${stage}/${name}`, info.sha256])
);
const before = Object.entries(tb.baselineArtifacts.before);
assert.equal(prior.length, 39);
assert.equal(before.length, 14);
for (const [file, digest] of prior) verify(`${ui}/${file}`, digest);
const pngs = git("ls-tree", "--name-only", `${commit}:${ui}/stage8/before`).toString().split("\n").filter((name) => name.endsWith(".png"));
assert.deepEqual(pngs.sort(), before.map(([name]) => name).sort());
for (const [name, info] of before) verify(`${ui}/stage8/before/${name}`, info.sha256);
for (const name of ["baseline.json", "baseline.md", "reviewer-report.md"]) {
  const bytes = verify(`${ui}/stage8/${name}`, tb.baselineArtifacts[name].sha256);
  if (name === "baseline.json") assert.equal(JSON.parse(bytes).web.digest, tb.baselineWeb.digest);
}
verify("node/core/application/runtime.py", tb.nodeReturnFix.runtime);
console.log(`Verified ${prior.length} prior files, ${before.length} before images, baseline, review and runtime at ${commit}.`);
