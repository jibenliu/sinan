// Historical reports refer to paths in the original release checkout. Only
// read that tree. A replay writes its own output outside the archived inputs.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const source = process.env.SINAN_UI_HISTORY;
if (!source) throw new Error("Set SINAN_UI_HISTORY to the archived release root for this historical tool.");
export const HISTORY_ROOT = path.resolve(source);
export const HISTORY_UI = path.join(HISTORY_ROOT, "docs/planning/AgentConsistency-1.0/evidence/ui");
if (!fs.statSync(HISTORY_UI, { throwIfNoEntry: false })?.isDirectory()) {
  throw new Error("SINAN_UI_HISTORY does not contain the historical UI evidence directory.");
}

export function verificationFile(stage) {
  const dir = fileURLToPath(new URL(`../../../.artifacts/ui/${stage}/`, import.meta.url));
  fs.mkdirSync(dir, { recursive: true });
  return path.join(dir, "verify.json");
}
