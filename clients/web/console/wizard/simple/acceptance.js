/*
 * Pure simple-mode acceptance helpers: refs parsing, catalog extraction from
 * the node list, allow-scope matching and selection facts. `simple.js` wraps
 * these with its mutable review state; `simple/view.js` renders the result.
 */

import { classifyObjectRef, MAX_TEXT } from "../../core/goal.js";

// Explicit parent mappings are case-sensitive. Keep their wire IDs private
// and intact, including project-defined names that are not numeric.
const CHECK_ID = /^[A-Za-z][A-Za-z0-9._-]{0,63}$/;

// The Host starter template checks the document only. Never infer that
// a repository has code tests merely because a worker can edit files.
function validAnalysisCheck(check) {
  const targets = check?.targets;
  return check?.acceptanceId === "ANALYSISDOC" &&
    Array.isArray(targets) && targets.length === 4 &&
    ["file_exists", "path_scope", "material_citations", "markdown_sections"].every((kind) =>
      targets.some((t) => t?.kind === kind && t.paths?.length === 1 && t.paths[0] === "docs/analysis.md"));
}

export function hasDocumentStarter(items) {
  const online = items.filter((node) => node?.online === true);
  return online.length > 0 && online.every(({ acceptanceChecks: checks }) => {
    return Array.isArray(checks) && checks.length === 1 && validAnalysisCheck(checks[0]);
  });
}

export const CODE_CHECK = "CODEUNIT";
export const ANALYSIS_CHECK = "ANALYSISDOC";
export const AGENT_CHECK = "AGENTWORK";
export const CODE_ROOT = "src/";

function onlineAgreement(items, predicate) {
  if (!Array.isArray(items)) return false;
  const online = items.filter((node) => node?.online === true);
  return online.length > 0 && online.every((node) =>
    Array.isArray(node.acceptanceChecks) && node.acceptanceChecks.some(predicate));
}

export function hasGeneralCode(items = []) {
  return onlineAgreement(items, (check) => check?.acceptanceId === AGENT_CHECK);
}

export function hasAnalysisChecks(items = []) {
  return onlineAgreement(items, validAnalysisCheck);
}

// A mixed code-and-document workspace advertises both groups. Simple mode
// should auto-select only the checks for the chosen delivery, while keeping a
// hand-edited selection available for review.
export function deliveryAcceptanceCatalog(catalog, delivery, codeMode = "agent") {
  if (!Array.isArray(catalog)) return [];
  if (delivery === "analysis") {
    const analysis = catalog.filter((item) => item.acceptanceId === ANALYSIS_CHECK);
    return analysis.length ? analysis : catalog;
  }
  const code = catalog.filter((item) => item.acceptanceId !== ANALYSIS_CHECK);
  if (codeMode === "tests") {
    return code.filter((item) => item.acceptanceId === CODE_CHECK);
  }
  const agent = code.filter((item) => item.acceptanceId === AGENT_CHECK);
  if (agent.length) return agent;
  return code.length ? code : catalog;
}

function validCodeRoot(path) {
  return typeof path === "string" && path.length <= 120 &&
    /^(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*\/)+$/.test(path);
}

function codeCheckScope(checks) {
  if (!Array.isArray(checks)) return null;
  const matches = checks.filter((item) => item?.acceptanceId === CODE_CHECK);
  if (matches.length !== 1) return null;
  const check = matches[0];
  const { assertionCount, paths, targets } = check;
  if (assertionCount !== 3 || !Array.isArray(paths) ||
      !Array.isArray(targets) || targets.length !== assertionCount) return null;
  const root = (kind) => {
    const entries = targets.find((target) => target?.kind === kind)?.paths;
    return Array.isArray(entries) && entries.length === 1 ? entries[0] : null;
  };
  const source = root("path_scope");
  if (!validCodeRoot(source) || root("tests_preserve") !== source) return null;
  const tests = root("no_path_changes");
  if (!validCodeRoot(tests) || source.toLowerCase().startsWith(tests.toLowerCase()) ||
      tests.toLowerCase().startsWith(source.toLowerCase()) ||
      paths.length !== 2 || !paths.includes(source) || !paths.includes(tests)) return null;
  const requirementChecks = check.requirementChecks;
  return { source, tests, assertionCount, ...(requirementChecks ? { requirementChecks } : {}) };
}

export function sameCodeScope(a, b) {
  return Boolean(a && b && a.source === b.source && a.tests === b.tests && a.assertionCount === b.assertionCount &&
    JSON.stringify(a.requirementChecks) === JSON.stringify(b.requirementChecks));
}

// Require agreement before offering a project-wide default. An unrelated
// read-only tool can have no checks, but cannot supply write permission.
export function codeStarterScope(items = []) {
  if (!Array.isArray(items) || items.some((node) =>
    ["OPTIONAL", "REQUIRED"].includes(node?.acceptanceCapabilities?.mode))) return null;
  let scope = null;
  for (const node of items) {
    if (node?.online !== true) continue;
    const actions = Array.isArray(node.availableActions) ? node.availableActions : [];
    if (actions.includes("read") && !actions.includes("write") && !node.acceptanceChecks?.length) continue;
    const next = codeCheckScope(node.acceptanceChecks);
    if (!next || (scope && !sameCodeScope(scope, next))) return null;
    scope = next;
  }
  return scope;
}

export function hasCodeStarter(items) {
  return Boolean(codeStarterScope(items));
}

export function validCodePath(path, source = CODE_ROOT) {
  // The execution guard treats '#' as a fragment delimiter. Reject it and
  // any spelling that would normalize to a different permission.
  if (!validCodeRoot(source) || typeof path !== "string" || !path.startsWith(source) ||
      /[#?\u0000-\u001f\u007f]/.test(path)) return false;
  if (path.split("/").some((part) => part.trim() !== part)) return false;
  const ref = "path:" + path;
  const parsed = classifyObjectRef(ref);
  return ref.length <= MAX_TEXT && parsed.kind === "path" && parsed.normalized === ref;
}

const CODE_EXTENSIONS = new Set([
  "py", "js", "mjs", "cjs", "jsx", "ts", "mts", "cts", "tsx", "vue", "svelte", "html", "css", "scss",
  "go", "rs", "java", "kt", "kts", "scala", "swift", "m", "mm", "c", "h", "cc", "hh", "cpp", "hpp",
  "cxx", "hxx", "cs", "php", "rb", "dart", "lua", "sh",
]);

// Treat the advertised root literally, including any dots. Only an explicit
// click narrows the default grant. Never replace a user-edited scope.
export function suggestedCodeFile(requirement, scope, source = CODE_ROOT) {
  if (!validCodeRoot(source) || scope !== source || typeof requirement !== "string") return "";
  const parts = requirement.split(source);
  if (parts.length !== 2 || !/(?:^|[\s"'\x60(（，、：:])$/.test(parts[0])) return "";
  const match = parts[1].match(/^(?:[\p{L}\p{N}_.-]+\/)*[\p{L}\p{N}_.-]+\.([A-Za-z]+)(?=$|[\s"'\x60)），。！？、,:;；]|\.(?=\s|$))/u);
  if (!match || !CODE_EXTENSIONS.has(match[1].toLowerCase())) return "";
  const file = source + match[0];
  return validCodePath(file, source) ? file : "";
}

export function parseSimpleAcceptance(value) {
  const parts = String(value || "")
    .split(/[,，;；\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const refs = [];
  const seen = new Set();
  for (const ref of parts) {
    if (!CHECK_ID.test(ref)) return { ok: false, refs: [] };
    if (!seen.has(ref)) {
      seen.add(ref);
      refs.push(ref);
    }
  }
  if (!refs.length || refs.length > 12) return { ok: false, refs: [] };
  return { ok: true, refs };
}

export function acceptanceCatalog(nodesState, selectedNodeId) {
  if (nodesState.status !== "ok") return [];
  const compatible = nodesState.compatible instanceof Set ? nodesState.compatible : null;
  const byId = new Map();
  for (const node of nodesState.items || []) {
    if (!node || node.online !== true || node.nodeId !== selectedNodeId ||
        !compatible?.has(selectedNodeId)) continue;
    const checks = Array.isArray(node.acceptanceChecks) ? node.acceptanceChecks : [];
    for (const check of checks) {
      if (!check || typeof check !== "object") continue;
      const id = String(check.acceptanceId || "").trim();
      if (!CHECK_ID.test(id) || byId.has(id)) continue;
      const targets = Array.isArray(check.targets) ? check.targets : [];
      // A protected path must stay unchanged. It does not need write permission.
      const paths = targets.length
        ? targets.filter(({ kind }) => !["file_not_modified", "no_path_changes"].includes(kind))
            .flatMap((target) => target.paths)
        : check.paths;
      byId.set(id, {
        targets,
        acceptanceId: id,
        summary: String(check.summary || ""),
        assertionCount: Number(check.assertionCount || 0),
        paths: Array.isArray(paths) ? paths.map((item) => String(item || "")).filter(Boolean) : [],
      });
    }
  }
  return Array.from(byId.values()).sort((a, b) => a.acceptanceId.localeCompare(b.acceptanceId));
}

export function simplePathMatchesAllow(checkPath, allowList) {
  const p = String(checkPath || "").replace(/\/+$/, "");
  if (!p) return false;
  return (allowList || []).some((item) => {
    const allowed = String(item || "").replace(/\/+$/, "");
    return Boolean(allowed) && (p === allowed || p.startsWith(allowed + "/") || allowed.startsWith(p + "/"));
  });
}

export function simpleAllowList(draft) {
  return (draft.goal && draft.goal.allow ? draft.goal.allow : [])
    .map((clause) => String(clause && clause.objectRef ? clause.objectRef : "").replace(/^path:/, ""))
    .filter(Boolean);
}

export function simpleCheckMatchesAllow(check, allowList) {
  // A check with several paths can fail on any of them; only consider it
  // compatible when all its checked paths are inside the plan's allow scope.
  return !check.paths.length || check.paths.every((path) => simplePathMatchesAllow(path, allowList));
}

export function acceptanceFacts({ catalog, allowList, value }) {
  const selected = String(value || "")
    .split(/[,，;；\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const matching = catalog.filter((check) => simpleCheckMatchesAllow(check, allowList));
  const mismatched = catalog.filter(
    (check) => selected.includes(check.acceptanceId) && !simpleCheckMatchesAllow(check, allowList)
  );
  const unknown = selected.filter(
    (id) => !catalog.some((check) => check.acceptanceId === id)
  );
  return { catalog, allowList, selected, matching, mismatched, unknown };
}

// A directory restriction alone cannot verify the document. Match every
// required check to the actual output, including after a manual deselection.
export function analysisCovered(facts, path, profile) {
  const kinds = new Set(["file_exists", "path_scope", "material_citations", "markdown_sections",
    ...(profile.defaultAcceptanceChecks || [])]);
  for (const check of facts.matching) {
    if (!facts.selected.includes(check.acceptanceId)) continue;
    for (const target of check.targets) {
      const covers = target.kind === "path_scope"
        ? target.paths.some((p) => path === p || path.startsWith(p.replace(/\/+$/, "") + "/"))
        : target.paths.includes(path);
      if (covers) kinds.delete(target.kind);
    }
  }
  return kinds.size === 0;
}
