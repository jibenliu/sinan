import { timeLabel } from "../../core/format.js";

// Only the explicit picker action captures a version. Saved ids are hints.
const SESSION_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const COMMIT = /^[0-9a-f]{40}(?:[0-9a-f]{24})?$/;

function normalizeDevelopmentSession(item, project, node) {
  if (item?.projectId !== project || item.nodeId !== node ||
      typeof item.sessionId !== "string" || !SESSION_ID.test(item.sessionId)) return null;
  const { sessionId, state, branch, latestTaskId, latestTaskState, headCommit, baseCommit } = item;
  let blocked = "";
  if (state === "NEEDS_SYNC") blocked = "wizardSimpleDevelopmentSessionStateNeedsSync";
  else if (state === "CLOSED") blocked = "wizardSimpleDevelopmentSessionStateClosed";
  else if (item.activeTaskId) blocked = "wizardSessionBusy";
  else if (
    state !== "ACTIVE" || item.activeTaskId !== null || branch !== "sinan/" + sessionId ||
    !["ACCEPTED", "ACCEPTED_NO_COMMIT"].includes(latestTaskState) ||
    typeof latestTaskId !== "string" || !latestTaskId || latestTaskId.length > 200 ||
    typeof headCommit !== "string" || !COMMIT.test(headCommit) ||
    typeof baseCommit !== "string" || !COMMIT.test(baseCommit)
  ) blocked = "wizardSessionIncomplete";
  return {
    sessionId, branch, blocked, updatedAt: item.updatedAt, createdAt: item.createdAt,
    version: blocked ? null : { latestTaskId, baseCommit, headCommit },
  };
}

export function sessionOptionLabels(T, items) {
  // Keep names supplied by the user. Machine-generated ids belong in the disclosure.
  const labels = items.map((item) => [
    item.sessionId.startsWith("sess-") ? "" : item.sessionId,
    timeLabel(item, T),
    item.blocked ? T(item.blocked) : "",
  ].filter(Boolean).join(" · "));
  // Two sessions may have the same update minute. Their option values always
  // retain the exact session id, even when the readable labels collide.
  return labels.map((label, index) => {
    const matches = labels.filter((other) => other === label).length;
    if (matches === 1) return label;
    const position = labels.slice(0, index + 1).filter((other) => other === label).length;
    return label + " (" + position + "/" + matches + ")";
  });
}

export function createSessionPicker({ ui, store, nodes }) {
  let selectedId = "";
  let choice = null;
  let listing = { status: "idle", items: [] };

  function target() {
    const { projectId, selectedNodeId, actor } = store.draft;
    const worker = nodes.nodesState.items.find((item) => item.nodeId === selectedNodeId);
    const supported = worker?.workspace?.supportsSessionVersion === true;
    return {
      projectId, selectedNodeId, supported,
      key: JSON.stringify([projectId, selectedNodeId, actor, supported]),
    };
  }

  function currentList() {
    return listing.key === target().key ? listing : { status: "idle", items: [] };
  }

  async function loadDevelopmentSessions({ force = false, lookup = null } = {}) {
    const { key, projectId, selectedNodeId, supported } = target();
    if (lookup === null && !force && key === listing.key &&
        ["loading", "ready"].includes(listing.status)) return listing;
    if (!projectId || !selectedNodeId || !supported || !ui.bridge?.api) {
      listing = { key, status: "unavailable", items: [] };
      return listing;
    }
    // Looking up an older id only adds an option. The user must still
    // select the version after seeing the returned task and commit.
    const previous = currentList();
    const pending = { key, status: "loading", items: [] };
    listing = pending;
    function obsolete() {
      if (ui.destroyed || listing !== pending) return true;
      if (key === target().key) return false;
      invalidate();
      return true;
    }
    try {
      const path = "/v1/projects/" + encodeURIComponent(projectId);
      if (lookup !== null) {
        if (!SESSION_ID.test(lookup)) throw new Error("invalid session id");
        const raw = await ui.bridge.api(path + "/development-sessions/" + encodeURIComponent(lookup));
        if (obsolete()) return currentList();
        const item = normalizeDevelopmentSession(raw, projectId, selectedNodeId);
        if (!item || item.sessionId !== lookup) throw new Error("unavailable session");
        const others = previous.items.filter((entry) => entry.sessionId !== lookup);
        listing = { key, status: "ready", items: [item, ...others.slice(0, 20)], hasMore: true };
      } else {
        const raw = await ui.bridge.api(path +
          "/development-sessions?limit=20&nodeId=" + encodeURIComponent(selectedNodeId));
        if (obsolete()) return currentList();
        if (!Array.isArray(raw?.items)) throw new Error("invalid session list");
        const items = raw.items.map((item) => normalizeDevelopmentSession(item, projectId, selectedNodeId))
          .filter(Boolean).slice(0, 20);
        listing = { key, status: "ready", items, hasMore: raw.hasMore === true };
      }
      if (!selected()) choice = null;
    } catch {
      if (obsolete()) return currentList();
      choice = null;
      listing = lookup === null
        ? { key, status: "error", items: [] }
        : { ...previous, lookupError: true };
    }
    return listing;
  }

  function select(id, restore = false) {
    selectedId = String(id || "");
    const list = currentList();
    if (list.lookupError) listing = { ...list, lookupError: false };
    const item = list.items.find((item) => item.sessionId === selectedId);
    choice = !restore && item?.version ? { ...item, key: list.key } : null;
  }

  function selected() {
    const list = currentList();
    if (!choice || choice.key !== list.key) return null;
    const item = list.items.find((item) => item.sessionId === selectedId);
    if (!item?.version || Object.keys(choice.version).some(
      (key) => item.version[key] !== choice.version[key]
    )) return null;
    return choice;
  }

  function invalidate() {
    choice = null;
    listing = { status: "idle", items: [] };
  }

  return {
    loadDevelopmentSessions, select, invalidate,
    get id() { return selectedId; },
    get list() { return currentList(); },
    get selected() { return selected(); },
    get blocked() { return Boolean(selectedId && !selected()); },
  };
}
