/*
 * Rename-round (Sinan) provenance:
 *  - accepted base = Stage 5 accepted evidence + planning docs + contracts
 *    (immutable; 1001 files) plus pre-rename cross-surface snapshot (189 files:
 *    clients/web, quality/ui, deploy, examples, scripts, docs/pilot, root docs).
 *  - candidate = current working tree after the Sinan rename.
 *  - immutable files must be byte-identical; rename-scope changes are allowed
 *    only in clients/web (web task-152) and quality/ui (ops task-154 harness/README);
 *    services/coordinator, node, contracts must keep identical area digests.
 */
import { HISTORY_ROOT, HISTORY_UI } from "./history.mjs";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import { EVIDENCE_DIR, REPO_ROOT, relPath } from "./harness.mjs";

export const RENAME_EVIDENCE_DIR = path.join(EVIDENCE_DIR, "..", "rename-sinan");
export const RENAME_BASE_JSON = path.join(HISTORY_UI, "rename-sinan", "base-stage5.json");
export const RENAME_BASE_SNAPSHOT = path.join(HISTORY_UI, "rename-sinan", "base-stage5-snapshot.json");
export const RENAME_SNAPSHOT_AT = "2026-12-24T20:10:00Z";
const EXCLUDED_DIRS = new Set(["node_modules", ".smoke", "__pycache__", ".pytest_cache", ".git", "__pycache__"]);
export const IMMUTABLE_ROOTS = ["docs/planning", "docs/legacy", "contracts"];
export const IMMUTABLE_FILES = ["docs/README.md"];
export const RENAME_SCOPE_ROOTS = ["clients/web", "quality/ui", "deploy", "examples", "scripts", "docs/pilot"];
export const RENAME_SCOPE_FILES = ["README.md", "UI-REDESIGN-PROMPTS.md", "pyproject.toml", "uv.lock", ".gitignore"];
export const ALLOWED_CHANGED_AREAS = ["clients/web", "quality/ui", "docs/pilot"];
export const COMPARE_AREAS = ["clients/web", "contracts", "services/coordinator", "deploy", "quality/ui", "docs/pilot", "scripts", "node", "examples"];

export function sha256File(file) {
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
export function collectBaseFiles() {
  const out = {};
  for (const root of IMMUTABLE_ROOTS) for (const rel of walk(path.join(REPO_ROOT, root))) out[rel] = { sha256: sha256File(path.join(REPO_ROOT, rel)), bytes: fs.statSync(path.join(REPO_ROOT, rel)).size, scope: "immutable" };
  for (const rel of IMMUTABLE_FILES) if (fs.existsSync(path.join(REPO_ROOT, rel))) out[rel] = { sha256: sha256File(path.join(REPO_ROOT, rel)), bytes: fs.statSync(path.join(REPO_ROOT, rel)).size, scope: "immutable" };
  for (const root of RENAME_SCOPE_ROOTS) for (const rel of walk(path.join(REPO_ROOT, root))) out[rel] = { sha256: sha256File(path.join(REPO_ROOT, rel)), bytes: fs.statSync(path.join(REPO_ROOT, rel)).size, scope: "renameScope" };
  for (const rel of RENAME_SCOPE_FILES) if (fs.existsSync(path.join(REPO_ROOT, rel))) out[rel] = { sha256: sha256File(path.join(REPO_ROOT, rel)), bytes: fs.statSync(path.join(REPO_ROOT, rel)).size, scope: "renameScope" };
  return out;
}
function areaDigest(filesMap) {
  const hash = crypto.createHash("sha256");
  let bytes = 0;
  for (const rel of Object.keys(filesMap).sort()) {
    hash.update(rel); hash.update("\0"); hash.update(Buffer.from(filesMap[rel].sha256, "hex")); hash.update("\0"); bytes += filesMap[rel].bytes;
  }
  return { files: Object.keys(filesMap).length, bytes, sha256: hash.digest("hex") };
}
function hashTree(area, filesMap) {
  const hash = crypto.createHash("sha256");
  let bytes = 0;
  const entries = Object.entries(filesMap).map(([rel, e]) => ({ rel, relative: rel.slice(area.length + 1) })).sort((a, b) => (a.relative < b.relative ? -1 : a.relative > b.relative ? 1 : 0));
  for (const e of entries) {
    const data = fs.readFileSync(path.join(REPO_ROOT, e.rel));
    hash.update(e.relative); hash.update("\0"); hash.update(data); hash.update("\0"); bytes += data.length;
  }
  return { files: entries.length, bytes, sha256: hash.digest("hex") };
}
export function renameProvenance() {
  const base = JSON.parse(fs.readFileSync(RENAME_BASE_JSON, "utf8"));
  const snapshot = JSON.parse(fs.readFileSync(RENAME_BASE_SNAPSHOT, "utf8"));
  const changed = [];
  const prunedScreenshots = [];
  const missingRetained = [];
  const unchanged = { immutable: 0, renameScope: 0 };
  for (const [rel, meta] of Object.entries(snapshot.files)) {
    const abs = path.join(rel.startsWith("docs/") ? HISTORY_ROOT : REPO_ROOT, rel);
    // Screenshot retention policy (evidence/ui/README.md, 2026-12-25): Stage 1-5 PNG matrices pruned.
    if (!fs.existsSync(abs) && /\.png$/.test(rel) && /^docs\/planning\/AgentConsistency-1\.0\/evidence\/ui\/stage(1|2|3a|3b|4|5)\//.test(rel)) { prunedScreenshots.push(rel); continue; }
    if (!fs.existsSync(abs)) missingRetained.push(rel);
    const same = fs.existsSync(abs) && sha256File(abs) === meta.sha256;
    if (!same) changed.push({ path: rel, scope: meta.scope, area: rel.split("/")[0] });
    else if (meta.scope === "immutable") unchanged.immutable += 1;
    else unchanged.renameScope += 1;
  }
  const currentFiles = {};
  for (const root of ["clients/web", "contracts", "services/coordinator", "deploy", "quality/ui", "docs/pilot", "scripts", "node", "examples"]) {
    for (const rel of walk(path.join(REPO_ROOT, root))) currentFiles[rel] = { sha256: sha256File(path.join(REPO_ROOT, rel)), bytes: fs.statSync(path.join(REPO_ROOT, rel)).size };
  }
  const areas = {};
  const areaDigests = {};
  const hashTrees = {};
  for (const area of COMPARE_AREAS) {
    const map = {};
    for (const [rel, meta] of Object.entries(currentFiles)) if (rel === area || rel.startsWith(area + "/")) map[rel] = meta;
    areas[area] = map;
    areaDigests[area] = areaDigest(map);
    hashTrees[area] = hashTree(area, map);
  }
  const changedAreas = COMPARE_AREAS.filter((a) => base.areaDigests?.[a]?.sha256 !== areaDigests[a].sha256);
  const changedAreasAllowed = changedAreas.every((a) => ALLOWED_CHANGED_AREAS.includes(a));
  return {
    schemaVersion: "1",
    snapshotAt: base.snapshotAt || RENAME_SNAPSHOT_AT,
    base: {
      acceptedStage5: base.acceptedStage5,
      snapshot: { path: relPath(RENAME_BASE_SNAPSHOT), sha256: sha256File(RENAME_BASE_SNAPSHOT), totalFiles: snapshot.totalFiles, immutableFiles: snapshot.immutableFiles, renameScopeFiles: snapshot.renameScopeFiles },
      immutableCounts: snapshot.immutableCounts,
      renameScopeCounts: snapshot.renameScopeCounts,
      prunedScreenshots: prunedScreenshots.length,
      prunedScreenshotPolicy: "evidence/ui/README.md (2026-12-25): Stage 1-5 PNG matrices intentionally pruned; retained metadata must stay byte-identical.",
      missingRetained,
      note: base.note,
    },
    candidate: {
      web: hashTrees["clients/web"],
      coordinator: hashTrees["services/coordinator"],
      contracts: hashTrees.contracts,
      node: hashTrees.node,
      areas,
      areaDigests,
      hashTree: hashTrees,
      changedAreas,
      changedAreasAllowed,
      changed: changed.map((c) => c.path),
      unchanged,
      totalSnapshotFiles: snapshot.totalFiles,
      note: "Immutable evidence/planning/contracts must be byte-identical; rename-scope changes are allowed only in clients/web (web task-152) and quality/ui (ops task-154 harness/README/evidence scripts). services/coordinator, node and contracts must keep identical area digests.",
    },
  };
}
export function renameEvidenceDocs() {
  const docs = {};
  const add = (key, rel) => {
    const p = path.join(rel.startsWith("docs/") ? HISTORY_ROOT : REPO_ROOT, rel);
    if (fs.existsSync(p)) docs[key] = { path: rel, sha256: sha256File(p), bytes: fs.statSync(p).size };
  };
  add("report", relPath(path.join(RENAME_EVIDENCE_DIR, "report.md")));
  add("manifest", relPath(path.join(RENAME_EVIDENCE_DIR, "manifest.json")));
  add("checks", relPath(path.join(RENAME_EVIDENCE_DIR, "checks.json")));
  add("capabilityMatrix", path.join("docs/planning/AgentConsistency-1.0/evidence/ui/rename-sinan/capability-matrix.md"));
  add("notes", path.join("docs/planning/AgentConsistency-1.0/evidence/ui/rename-sinan/notes.md"));
  add("base", path.join("docs/planning/AgentConsistency-1.0/evidence/ui/rename-sinan/base-stage5.json"));
  add("snapshot", path.join("docs/planning/AgentConsistency-1.0/evidence/ui/rename-sinan/base-stage5-snapshot.json"));
  add("baseline", "quality/ui/test_baseline_rename.json");
  add("pilot", "docs/pilot/STAGE5A-REVIEW-NOTE.md");
  return docs;
}
