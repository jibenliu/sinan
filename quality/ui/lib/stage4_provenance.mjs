/*
 * Stage 4 provenance: base = accepted Stage 3B evidence (snapshot) and
 * accepted Stage 3B product area digests/hashTrees (from stage3b/checks.json);
 * candidate = current working tree. Stage 1/2/3A/3B evidence are immutable
 * (except the disclosed stage3a/checks.json tooling overwrite + INTEGRITY-NOTE).
 *
 * Per-file base hashes exist only for evidence (snapshot). For product areas,
 * unchanged areas are compared exactly via areaDigests; for Stage 4-touched
 * areas (clients/web, quality/ui, docs/pilot) changed files are the files
 * modified/added after the accepted Stage 3B snapshot timestamp (mtime), since
 * Stage 3A/3B product files were untracked working-tree edits.
 */
import { HISTORY_UI } from "./history.mjs";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import { EVIDENCE_DIR, REPO_ROOT, relPath, runSync } from "./harness.mjs";

export const STAGE4_EVIDENCE_DIR = path.join(EVIDENCE_DIR, "..", "stage4");
const BASE_JSON = path.join(HISTORY_UI, "stage4", "base-stage3b.json");
const BASE_SNAPSHOT = path.join(HISTORY_UI, "stage4", "base-stage3b-snapshot.json");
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
const MTIME_TOUCHED_AREAS = new Set(["clients/web", "quality/ui", "docs/pilot"]);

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

export function loadStage4Base() {
  const base = JSON.parse(fs.readFileSync(BASE_JSON, "utf8"));
  const snapshot = JSON.parse(fs.readFileSync(BASE_SNAPSHOT, "utf8"));
  return { base, snapshot };
}

export function loadStage3bTestBaseline() {
  const file = path.join(REPO_ROOT, "quality/ui/test_baseline_stage3b.json");
  if (!fs.existsSync(file)) return null;
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

export function stage4Provenance() {
  const { base } = loadStage4Base();
  const accepted = base.acceptedProduct || {};
  const baseAreas = accepted.areaDigests || {};
  const baseHashTrees = accepted.hashTree || {};
  const snapshotAt = Date.parse((accepted && accepted.stage4SnapshotAt) || "2026-12-24T17:25:00Z");
  const currentAreas = {};
  const areaDigests = {};
  const hashTrees = {};
  const changedAreas = [];
  const changedFiles = { added: [], modified: [], byArea: {} };
  for (const area of COMPARE_AREAS) {
    const currentFiles = {};
    for (const rel of walk(path.join(REPO_ROOT, area))) {
      currentFiles[rel] = {
        sha256: sha256File(path.join(REPO_ROOT, rel)),
        bytes: fs.statSync(path.join(REPO_ROOT, rel)).size,
      };
    }
    currentAreas[area] = currentFiles;
    areaDigests[area] = areaDigest(currentFiles);
    hashTrees[area] = hashTree(area, currentFiles);
    const baseDigest = baseAreas[area]?.sha256 || null;
    if (!baseDigest || baseDigest !== areaDigests[area].sha256) {
      changedAreas.push(area);
      if (MTIME_TOUCHED_AREAS.has(area)) {
        for (const rel of Object.keys(currentFiles)) {
          const stat = fs.statSync(path.join(REPO_ROOT, rel));
          if (stat.mtimeMs > snapshotAt) {
            changedFiles.modified.push(rel);
            changedFiles.byArea[area] = (changedFiles.byArea[area] || 0) + 1;
          }
        }
      } else {
        changedFiles.byArea[area] = null; // area changed but per-file list unavailable
      }
    }
  }
  // Files added in Stage 4 are mtime-new under the touched areas; all are in
  // `modified` above (added or modified). For clarity split by checking whether
  // the path existed at Stage 3B: committed index paths + known 3B files list is
  // not available, so `modified` is labelled "added or modified after 3B snapshot".
  changedFiles.modified.sort();
  const gitStatus = runSync("git", ["status", "--porcelain=v1"]);
  const indexTree = (runSync("git", ["write-tree"]).stdout || "").trim() || null;
  const head = {
    commit: (runSync("git", ["rev-parse", "HEAD"]).stdout || "").trim() || null,
    subject: (runSync("git", ["log", "-1", "--pretty=%s"]).stdout || "").trim() || null,
  };
  return {
    base: {
      stage: "3B",
      acceptedEvidence: base.acceptedStage3B,
      web: accepted.web,
      coordinator: accepted.coordinator,
      snapshotAt: (accepted && accepted.stage4SnapshotAt) || null,
    },
    candidate: {
      areas: Object.fromEntries(COMPARE_AREAS.map((a) => [a, { files: areaDigests[a].files, bytes: areaDigests[a].bytes, sha256: areaDigests[a].sha256 }])),
      areaDigests,
      hashTree: hashTrees,
      changedAreas,
      changedFiles,
      git: {
        head,
        indexTree,
        statusSummary: gitStatus.stdout.split("\n").filter(Boolean).length,
        note: "Stage 3A/3B/4 edits are working-tree/untracked on top of the Stage 2 index; no agent commit.",
      },
      stage4TouchedAreasNote: "clients/web, quality/ui and docs/pilot changed-file lists = files with mtime after the accepted Stage 3B snapshot (base per-file hashes for untracked 3A/3B files were not snapshotted); all other areas are digest-compared against Stage 3B accepted digests.",
    },
  };
}

export function stage4EvidenceDocs() {
  const files = {
    report: "report.md",
    manifest: "manifest.json",
    checks: "checks.json",
    capabilityMatrix: "capability-matrix.md",
    deferrals: "deferrals.md",
    testBaseline: null,
    base: "base-stage3b.json",
    baseSnapshot: "base-stage3b-snapshot.json",
  };
  const out = {};
  for (const [key, name] of Object.entries(files)) {
    if (!name) continue;
    const file = ["checks", "manifest", "report"].includes(key)
      ? path.join(STAGE4_EVIDENCE_DIR, name)
      : path.join(HISTORY_UI, "stage4", name);
    if (fs.existsSync(file)) {
      out[key] = { path: relPath(file), sha256: sha256File(file), bytes: fs.statSync(file).size };
    }
  }
  const baseline = path.join(REPO_ROOT, "quality/ui/test_baseline_stage4.json");
  if (fs.existsSync(baseline)) out.testBaseline = { path: relPath(baseline), sha256: sha256File(baseline), bytes: fs.statSync(baseline).size };
  return out;
}
