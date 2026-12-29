/*
 * Stage 2 provenance: base = accepted Stage 1 candidate snapshot
 * (evidence/ui/stage2/base-stage1.json + base-stage1-snapshot.json);
 * candidate = current working tree. Stage 1 evidence files are immutable and
 * are not rewritten by Stage 2.
 */

import { HISTORY_ROOT, HISTORY_UI } from "./history.mjs";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

import { EVIDENCE_DIR, REPO_ROOT, relPath, runSync } from "./harness.mjs";

export const STAGE2_EVIDENCE_DIR = path.join(EVIDENCE_DIR, "..", "stage2");
const BASE_JSON = path.join(HISTORY_UI, "stage2", "base-stage1.json");
const BASE_SNAPSHOT = path.join(HISTORY_UI, "stage2", "base-stage1-snapshot.json");
const EXCLUDED_DIRS = new Set(["node_modules", ".smoke", "__pycache__", ".pytest_cache", ".git"]);
const COMPARE_AREAS = [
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

export function loadStage2Base() {
  const base = JSON.parse(fs.readFileSync(BASE_JSON, "utf8"));
  const snapshot = JSON.parse(fs.readFileSync(BASE_SNAPSHOT, "utf8"));
  return { base, snapshot };
}

export function loadStage2TestBaseline() {
  return JSON.parse(fs.readFileSync(path.join(REPO_ROOT, "quality/ui/test_baseline_stage2.json"), "utf8"));
}

export function stage2Provenance() {
  const { base, snapshot } = loadStage2Base();
  const currentAreas = {};
  const changed = [];
  let added = 0;
  let modified = 0;
  let deleted = 0;
  const byArea = {};
  for (const area of COMPARE_AREAS) {
    const baseFiles = snapshot.areas[area] || {};
    const currentFiles = {};
    for (const rel of walk(path.join(REPO_ROOT, area))) {
      currentFiles[rel] = { sha256: sha256File(path.join(REPO_ROOT, rel)), bytes: fs.statSync(path.join(REPO_ROOT, rel)).size };
    }
    currentAreas[area] = currentFiles;
    const paths = new Set([...Object.keys(baseFiles), ...Object.keys(currentFiles)]);
    for (const rel of [...paths].sort()) {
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
  }
  const gitStatus = runSync("git", ["status", "--porcelain=v1"]);
  const statusLines = gitStatus.stdout ? gitStatus.stdout.split("\n").filter(Boolean) : [];
  const untracked = runSync("git", ["ls-files", "--others", "--exclude-standard"]).stdout.split("\n").filter(Boolean);
  const treeDigest = (area) => {
    const map = currentAreas[area];
    if (!map) return null;
    return areaDigest(map);
  };
  return {
    base: {
      kind: "stage1-accepted-candidate",
      description:
        "Stage 2 base = accepted Stage 1 candidate (ui-reviewer 0 P0/P1, lead metadata correction). Stage 1 web/coordinator/harness digests and Stage 1 evidence are frozen; deploy/contracts/pilot/planning were captured in base-stage1-snapshot.json at 2026-12-24T11:09:06Z before any Stage 2 edits.",
      stage1: base.stage1Evidence,
      snapshot: base.baseSnapshot,
      baseJsonSha256: sha256File(BASE_JSON),
      baseSnapshotSha256: sha256File(BASE_SNAPSHOT),
      stage1Integrity: base.stage1Integrity || null,
      remediation: base.remediation || null,
      repoState: base.repoState || null,
      note: base.note,
    },
    candidate: {
      description:
        "Stage 2 tree measured against the Stage 1 accepted snapshot. HEAD is external commit 1726b38 (amended 2026-12-24 19:56:20 local), which already includes Stage 2; task-133 review-remediation edits are staged/working-tree changes on top of it (no agent commit). Changed files/areas list only product/harness/doc areas (clients/web, services/coordinator, contracts, deploy, quality/ui, docs/pilot, scripts, node); Stage 2 evidence under docs/.../evidence/ui/stage2 is recorded by manifest evidenceDocs/checks and is not counted as a product change.",
      areaDigests: Object.fromEntries(COMPARE_AREAS.map((area) => [area, treeDigest(area)])),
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
        indexTree: runSync("git", ["write-tree"]).stdout || null,
        head: {
          commit: runSync("git", ["rev-parse", "HEAD"]).stdout || null,
          subject: runSync("git", ["log", "-1", "--format=%s"]).stdout || null,
          committedAt: runSync("git", ["log", "-1", "--format=%cI"]).stdout || null,
          includesStage2: true,
          note: base.repoState?.note || null,
        },
        worktreeNote:
          "Task-133 review-remediation changes are staged/working-tree edits on top of HEAD 1726b38; index/status counts are an as-captured snapshot and may move as workspace automation stages files. No agent commit.",
      },
      stage1EvidenceUnchanged: (() => {
        const manifest = base.stage1Evidence?.manifest;
        const checks = base.stage1Evidence?.checks;
        const report = base.stage1Evidence?.report;
        const actual = (entry) => {
          if (!entry?.path) return null;
          const file = path.join(HISTORY_ROOT, entry.path);
          return fs.existsSync(file) ? sha256File(file) : null;
        };
        return {
          manifest: actual(manifest) === manifest?.sha256,
          checks: actual(checks) === checks?.sha256,
          report: actual(report) === report?.sha256,
          capabilityMatrix: actual(base.stage1Evidence?.capabilityMatrix) === base.stage1Evidence?.capabilityMatrix?.sha256,
          deferrals: actual(base.stage1Evidence?.deferrals) === base.stage1Evidence?.deferrals?.sha256,
          integrityNoteAddedByTask129: fs.existsSync(
            path.join(HISTORY_UI, "stage1/INTEGRITY-NOTE.md")
          ),
          integrityNoteSha256: fs.existsSync(
            path.join(HISTORY_UI, "stage1/INTEGRITY-NOTE.md")
          )
            ? sha256File(
                path.join(HISTORY_UI, "stage1/INTEGRITY-NOTE.md")
              )
            : null,
        };
      })(),
    },
  };
}

export function stage2EvidenceDocs() {
  const docs = {};
  for (const [key, name] of [["capabilityMatrix", "capability-matrix.md"], ["deferrals", "deferrals.md"]]) {
    const file = path.join(HISTORY_UI, "stage2", name);
    docs[key] = fs.existsSync(file) ? { path: relPath(file), sha256: sha256File(file), bytes: fs.statSync(file).size } : null;
  }
  return docs;
}
