/*
 * Pure simple-mode acceptance helpers: refs parsing, catalog extraction from
 * the node list, allow-scope matching and selection facts. `simple.js` wraps
 * these with its mutable review state; `simple/view.js` renders the result.
 */

export function parseSimpleAcceptance(value) {
  const parts = String(value || "")
    .split(/[,，;；\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const refs = [];
  const seen = new Set();
  for (const raw of parts) {
    const ref = raw.toUpperCase();
    if (!/^AC\d{1,5}$/.test(ref)) return { ok: false, refs: [] };
    if (!seen.has(ref)) {
      seen.add(ref);
      refs.push(ref);
    }
  }
  if (!refs.length || refs.length > 12) return { ok: false, refs: [] };
  return { ok: true, refs };
}

export function acceptanceCatalog(nodesState) {
  if (nodesState.status !== "ok") return [];
  const compatible = nodesState.compatible instanceof Set ? nodesState.compatible : null;
  const byId = new Map();
  for (const node of nodesState.items || []) {
    if (!node || (compatible && !compatible.has(node.nodeId))) continue;
    const checks = Array.isArray(node.acceptanceChecks) ? node.acceptanceChecks : [];
    for (const check of checks) {
      if (!check || typeof check !== "object") continue;
      const id = String(check.acceptanceId || "").trim().toUpperCase();
      if (!/^AC\d{1,5}$/.test(id) || byId.has(id)) continue;
      byId.set(id, {
        acceptanceId: id,
        summary: String(check.summary || ""),
        assertionCount: Number(check.assertionCount || 0),
        paths: Array.isArray(check.paths) ? check.paths.map((item) => String(item || "")).filter(Boolean) : [],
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
    .map((item) => item.trim().toUpperCase())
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
