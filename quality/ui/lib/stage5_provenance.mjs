/*
 * Stage 5A provenance: base = accepted Stage 4 evidence/product (web d73e2f27,
 * report 3102f60b…, manifest f170cca8…, checks d6a78efc…) and the Stage 4 base
 * evidence snapshot; candidate = current working tree.
 *
 * Stage 5 changes are in clients/web (task-149), quality/ui (task-150 harness),
 * docs/pilot/evidence (task-150). Stage 1/2/3A/3B/4 evidence is immutable
 * (verified in stage5/base-stage4-snapshot.json); original Stage 3B base had
 * 619/620 byte-identical + 1 disclosed stage3b/checks.json exception, which is
 * now part of the accepted Stage 4 base snapshot (620/620 to Stage 4 base).
 */
import { HISTORY_ROOT, HISTORY_UI } from "./history.mjs";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import { EVIDENCE_DIR, REPO_ROOT, relPath } from "./harness.mjs";

export const STAGE5_EVIDENCE_DIR = path.join(EVIDENCE_DIR, "..", "stage5");
const BASE_JSON = path.join(HISTORY_UI, "stage5", "base-stage4.json");
const BASE_SNAPSHOT = path.join(HISTORY_UI, "stage5", "base-stage4-snapshot.json");
export const STAGE5_SNAPSHOT_AT = "2026-12-24T18:50:00Z";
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

export function loadStage5Base() {
  const base = JSON.parse(fs.readFileSync(BASE_JSON, "utf8"));
  const snapshot = JSON.parse(fs.readFileSync(BASE_SNAPSHOT, "utf8"));
  return { base, snapshot };
}

export function stage5Provenance() {
  const { base } = loadStage5Base();
  const accepted = base.acceptedStage4 || {};
  const baseAreas = accepted.areaDigests || {};
  const baseHashTrees = accepted.hashTree || {};
  const snapshotAt = Date.parse(base.stage5SnapshotAt || STAGE5_SNAPSHOT_AT);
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
        changedFiles.byArea[area] = null;
      }
    }
  }
  changedFiles.modified.sort();
  const added = [];
  const modified = [];
  for (const rel of changedFiles.modified) {
    if (baseHashTrees[rel.split("/")[0]] === undefined && baseAreas[rel.split("/")[0]] === undefined) added.push(rel);
    else modified.push(rel);
  }
  changedFiles.added = added;
  changedFiles.modified = modified;
  return {
    schemaVersion: "1",
    snapshotAt: new Date(snapshotAt).toISOString(),
    base: {
      acceptedStage4: accepted,
      snapshot: { path: relPath(BASE_SNAPSHOT), sha256: sha256File(BASE_SNAPSHOT), trackedFiles: Object.values(base.snapshot?.areas || {}).reduce((n, files) => n + Object.keys(files).length, 0) },
      knownExceptions: base.knownEvidenceExceptions || [],
      note: "Stage 1/2/3A/3B/4 accepted evidence is immutable; original Stage 3B base had 619/620 byte-identical + one disclosed stage3b/checks.json exception, now part of the accepted Stage 4 base snapshot (620/620).",
    },
    candidate: {
      web: hashTrees["clients/web"],
      webFrozen: base.candidateWeb || null,
      coordinator: hashTrees["services/coordinator"],
      areas: currentAreas,
      areaDigests,
      hashTree: hashTrees,
      changedAreas,
      changedFiles,
      changedAreasNote:
        "Unchanged areas are exact area-digest comparisons. For Stage 5-touched areas (clients/web, quality/ui, docs/pilot) changed files are mtime-after-Stage-4-base-snapshot (untracked-base limitation: new files appear in `modified`; `added` is usually empty). README/test-baseline files in quality/ui are mtime-new; web Stage 5A deltas are task-149.",
      snapshotAt: new Date(snapshotAt).toISOString(),
      git: { head: null, indexTree: null },
    },
  };
}

export function stage5EvidenceDocs() {
  const docs = {};
  const add = (name, key, file) => {
    if (fs.existsSync(file)) docs[key] = { path: relPath(file), sha256: sha256File(file), bytes: fs.statSync(file).size };
  };
  add("report", "report", path.join(STAGE5_EVIDENCE_DIR, "report.md"));
  add("manifest", "manifest", path.join(STAGE5_EVIDENCE_DIR, "manifest.json"));
  add("checks", "checks", path.join(STAGE5_EVIDENCE_DIR, "checks.json"));
  add("capability", "capabilityMatrix", path.join(HISTORY_UI, "stage5", "capability-matrix.md"));
  add("deferrals", "deferrals", path.join(HISTORY_UI, "stage5", "deferrals.md"));
  add("base", "base", path.join(HISTORY_UI, "stage5", "base-stage4.json"));
  add("snapshot", "snapshot", path.join(HISTORY_UI, "stage5", "base-stage4-snapshot.json"));
  add("baseline", "testBaseline", path.join(REPO_ROOT, "quality/ui/test_baseline_stage5.json"));
  add("pilot", "pilot", path.join(HISTORY_ROOT, "docs/pilot/STAGE5A-REVIEW-NOTE.md"));
  return docs;
}
