/*
 * Stage 3A provenance: base = accepted Stage 2 evidence + Stage 2 accepted
 * product tree (git index tree 06b8d002, HEAD 1726b38); candidate = current
 * working tree (task-135 clients/web + task-136 harness/evidence/docs edits).
 * Stage 1/2 evidence are immutable; this module verifies their hashes against
 * the snapshot captured in base-stage2-snapshot.json.
 */

import { HISTORY_ROOT, HISTORY_UI } from "./history.mjs";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import { EVIDENCE_DIR, REPO_ROOT, relPath, runSync } from "./harness.mjs";

export const STAGE3A_EVIDENCE_DIR = path.join(EVIDENCE_DIR, "..", "stage3a");
export const STAGE2_EVIDENCE_DIR = path.join(EVIDENCE_DIR, "..", "stage2");
const BASE_JSON = path.join(HISTORY_UI, "stage3a", "base-stage2.json");
const BASE_SNAPSHOT = path.join(HISTORY_UI, "stage3a", "base-stage2-snapshot.json");
const EXCLUDED_DIRS = new Set(["node_modules", ".smoke", "__pycache__", ".pytest_cache", ".git"]);
export const COMPARE_AREAS = [
  "clients/web",
  "services/coordinator",
  "contracts",
  "deploy",
  "quality/ui",
  "docs/pilot",
  "scripts",
  "node",
];

function sha256File(file) {
  return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

function walk(dir) {
  const files = [];
  if (!fs.existsSync(dir)) return files;
  const visit = (current) => {
    for (const entry of fs.readdirSync(current, { withFileTypes: true })) {
      if (EXCLUDED_DIRS.has(entry.name)) continue;
      if (entry.name === ".DS_Store" || entry.name.endsWith(".pyc")) continue;
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) visit(full);
      else if (entry.isFile()) files.push(relPath(full));
    }
  };
  visit(dir);
  return files.sort();
}

function areaDigest(filesMap) {
  const hash = crypto.createHash("sha256");
  let bytes = 0;
  for (const rel of Object.keys(filesMap).sort()) {
    hash.update(rel);
    hash.update("\0");
    hash.update(Buffer.from(filesMap[rel].sha256, "hex"));
    hash.update("\0");
    bytes += filesMap[rel].bytes;
  }
  return { files: Object.keys(filesMap).length, bytes, sha256: hash.digest("hex") };
}

function hashTree(area, filesMap) {
  const hash = crypto.createHash("sha256");
  let bytes = 0;
  const entries = Object.entries(filesMap)
    .map(([rel, entry]) => ({ rel, relative: rel.slice(area.length + 1) }))
    .sort((a, b) => (a.relative < b.relative ? -1 : a.relative > b.relative ? 1 : 0));
  for (const entry of entries) {
    const data = fs.readFileSync(path.join(REPO_ROOT, entry.rel));
    hash.update(entry.relative);
    hash.update("\0");
    hash.update(data);
    hash.update("\0");
    bytes += data.length;
  }
  return { files: entries.length, bytes, sha256: hash.digest("hex") };
}

export function loadStage3aBase() {
  const base = JSON.parse(fs.readFileSync(BASE_JSON, "utf8"));
  const snapshot = JSON.parse(fs.readFileSync(BASE_SNAPSHOT, "utf8"));
  return { base, snapshot };
}

export function loadStage3aTestBaseline() {
  const file = path.join(REPO_ROOT, "quality/ui/test_baseline_stage3a.json");
  if (!fs.existsSync(file)) return null;
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

export function stage3aProvenance() {
  const { base, snapshot } = loadStage3aBase();
  const currentAreas = {};
  const changed = [];
  let added = 0;
  let modified = 0;
  let deleted = 0;
  const byArea = {};
  const hashTrees = {};
  for (const area of COMPARE_AREAS) {
    const baseFiles = snapshot.areas[area] || {};
    const currentFiles = {};
    for (const rel of walk(path.join(REPO_ROOT, area))) {
      currentFiles[rel] = {
        sha256: sha256File(path.join(REPO_ROOT, rel)),
        bytes: fs.statSync(path.join(REPO_ROOT, rel)).size,
      };
    }
    currentAreas[area] = currentFiles;
    const allPaths = new Set([...Object.keys(baseFiles), ...Object.keys(currentFiles)]);
    for (const rel of [...allPaths].sort()) {
      const before = baseFiles[rel] || null;
      const after = currentFiles[rel] || null;
      if (!before && after) {
        added += 1;
        changed.push({ path: rel, status: "A", area });
        byArea[area] = (byArea[area] || 0) + 1;
      } else if (before && !after) {
        deleted += 1;
        changed.push({ path: rel, status: "D", area });
        byArea[area] = (byArea[area] || 0) + 1;
      } else if (before && after && before.sha256 !== after.sha256) {
        modified += 1;
        changed.push({ path: rel, status: "M", area });
        byArea[area] = (byArea[area] || 0) + 1;
      }
    }
    hashTrees[area] = hashTree(area, currentFiles);
  }
  const gitStatus = runSync("git", ["status", "--porcelain=v1"]);
  const statusLines = gitStatus.stdout ? gitStatus.stdout.split("\n").filter(Boolean) : [];
  const untracked = runSync("git", ["ls-files", "--others", "--exclude-standard"]).stdout.split("\n").filter(Boolean);
  const indexTree = runSync("git", ["write-tree"]).stdout || null;
  const head = {
    commit: runSync("git", ["rev-parse", "HEAD"]).stdout || null,
    subject: runSync("git", ["log", "-1", "--format=%s"]).stdout || null,
    committedAt: runSync("git", ["log", "-1", "--format=%cI"]).stdout || null,
    includesStage2: true,
    note: "HEAD is external commit 1726b38 (amended 2026-12-24 19:56:20 local), which includes Stage 2. Stage 3A task-135/136 edits are working-tree/untracked changes on top of the Stage 2 accepted index tree; no agent commit.",
  };
  // Evidence immutability: compare every Stage 1/2 evidence file with the
  // frozen snapshot captured before Stage 3A edits.
  const evidenceProblems = [];
  const prunedScreenshots = [];
  let evidenceChecked = 0;
  // Screenshot retention policy (evidence/ui/README.md, 2026-12-25): full PNG matrices for
  // accepted Stage 1-5 were intentionally pruned; retained metadata files MUST stay byte-identical.
  const isPrunedEvidencePng = (file) => /^docs\/planning\/AgentConsistency-1\.0\/evidence\/ui\/stage(1|2|3a|3b|4|5)\/.*\.png$/.test(file);
  for (const [group, map] of Object.entries(snapshot.evidence || {})) {
    for (const [file, meta] of Object.entries(map)) {
      if (!fs.existsSync(path.join(HISTORY_ROOT, file))) {
        if (isPrunedEvidencePng(file)) { prunedScreenshots.push(file); continue; }
        evidenceProblems.push({ group, file, problem: "missing" });
        evidenceChecked += 1;
        continue;
      }
      evidenceChecked += 1;
      const actual = sha256File(path.join(HISTORY_ROOT, file));
      if (actual !== meta.sha256) evidenceProblems.push({ group, file, problem: "changed", expected: meta.sha256, actual });
    }
  }
  // Also detect files added under stage1/stage2 evidence after the snapshot.
  const known = new Set([
    ...Object.keys(snapshot.evidence?.stage1Evidence || {}),
    ...Object.keys(snapshot.evidence?.stage2Evidence || {}),
  ]);
  const extras = [];
  for (const dir of ["stage1", "stage2"]) {
    for (const rel of walk(path.join(HISTORY_UI, dir))) {
      if (!known.has(rel)) extras.push(rel);
    }
  }
  return {
    base: {
      kind: "stage2-accepted",
      description:
        "Stage 3A base = accepted Stage 2 evidence (lead accepted/froze 2026-12-24) + Stage 2 accepted product tree = git index tree 06b8d002 at HEAD 1726b38, with 5 task-133 remediation files whose accepted edits were unstaged in the index snapshotted from accepted working-tree content (deploy README/smoke, capture_stage2, test_baseline_stage2, docs/pilot STAGE2). Snapshot captured before Stage 3A edits in base-stage2.json/base-stage2-snapshot.json; Stage 1/2 evidence files are immutable.",
      acceptedByLead: base.acceptedByLead,
      acceptedAt: base.acceptedAt,
      evidenceHashes: base.evidenceHashes,
      product: base.product,
      note: base.note,
      baseJsonSha256: sha256File(BASE_JSON),
      baseSnapshotSha256: sha256File(BASE_SNAPSHOT),
      stage2EvidenceUnchanged: evidenceProblems.length === 0 && extras.length === 0,
      evidenceChecked,
      evidenceProblems,
      evidenceExtras: extras,
      prunedScreenshots: prunedScreenshots.length,
      prunedScreenshotPolicy: "evidence/ui/README.md (2026-12-25): Stage 1-5 PNG matrices intentionally pruned; retained metadata must remain byte-identical.",
      evidenceRetainedChecked: evidenceChecked,
    },
    candidate: {
      description:
        "Stage 3A working tree measured against the Stage 2 accepted product snapshot (git index tree 06b8d002). Changed files/areas list only product/harness/doc areas; Stage 3A evidence under docs/.../evidence/ui/stage3a is recorded by manifest evidenceDocs/checks and is not counted as a product change. task-135 modifies clients/web; task-136 modifies quality/ui/deploy tests/docs; no app/coordinator/contracts/Caddy changes are expected from task-136.",
      areaDigests: Object.fromEntries(COMPARE_AREAS.map((area) => [area, areaDigest(currentAreas[area])])),
      hashTree: hashTrees,
      changedFiles: {
        total: changed.length,
        added,
        modified,
        deleted,
        byArea,
        paths: changed,
      },
      git: {
        statusLines: statusLines.length,
        statusDigest: crypto.createHash("sha256").update(statusLines.join("\n")).digest("hex"),
        untrackedCount: untracked.length,
        stagedCount: statusLines.filter((line) => line[0] !== " " && line[0] !== "?").length,
        unstagedCount: statusLines.filter((line) => line[1] !== " " && line[0] !== "?").length,
        indexTree,
        indexEqualsBase: indexTree === base.product?.indexTree,
        baseIndexTree: base.product?.indexTree || null,
        head,
        worktreeNote:
          "Stage 3A edits are working-tree/untracked on top of the Stage 2 accepted index tree (06b8d002); index/status counts are as-captured and may move as workspace automation stages files. No agent commit.",
      },
    },
  };
}

export function stage3aEvidenceDocs() {
  const docs = {};
  for (const [key, name] of [["capabilityMatrix", "capability-matrix.md"], ["deferrals", "deferrals.md"]]) {
    const file = path.join(HISTORY_UI, "stage3a", name);
    docs[key] = fs.existsSync(file) ? { path: relPath(file), sha256: sha256File(file), bytes: fs.statSync(file).size } : null;
  }
  return docs;
}

export function stage2FrozenEvidence() {
  const base = JSON.parse(fs.readFileSync(BASE_JSON, "utf8"));
  return {
    checks: base.evidenceHashes.checks,
    report: base.evidenceHashes.report,
    manifest: base.evidenceHashes.manifest,
    capabilityMatrix: base.evidenceHashes.capabilityMatrix,
    deferrals: base.evidenceHashes.deferrals,
    baseStage1: base.evidenceHashes.baseStage1,
    baseStage1Snapshot: base.evidenceHashes.baseStage1Snapshot,
    testBaseline: base.evidenceHashes.testBaseline,
    stage1IntegrityNote: base.evidenceHashes.stage1IntegrityNote,
    stage1ChecksCurrent: base.evidenceHashes.stage1ChecksCurrent,
  };
}
