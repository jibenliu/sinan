import { safeDeepLinkId } from "../core/format.js";
import { normalizeTab, tabUrlValue } from "../core/ui.js";

const VIEW_ALIASES = {
  needs: "needs",
  "needs-you": "needs",
  inprogress: "progress",
  "in-progress": "progress",
  progress: "progress",
  done: "done",
  tasks: "tasks",
  all: "tasks",
  list: "tasks",
  overview: "overview",
  nodes: "nodes",
  settings: "settings",
  advanced: "advanced",
  create: "create",
  workspace: "workspace",
};

// Query parameters the console is allowed to read or write. Unknown params are
// never copied into synced URLs; scenario/step are removed when leaving create.
const URL_ALLOWED_PARAMS = Object.freeze([
  "task",
  "approval",
  "tab",
  "project",
  "view",
  "step",
  "scenario",
  "lang",
  "theme",
  "legacy",
]);

function safeParams() {
  try {
    return new URLSearchParams(globalThis.location ? globalThis.location.search : "");
  } catch {
    return new URLSearchParams("");
  }
}

function queryProjectValue() {
  const raw = safeParams().get("project") || "";
  return safeDeepLinkId(raw.trim(), { project: true });
}

function queryTaskValue() {
  return safeDeepLinkId((safeParams().get("task") || "").trim());
}

function queryApprovalValue() {
  return safeDeepLinkId((safeParams().get("approval") || "").trim());
}

function queryViewValue() {
  const raw = (safeParams().get("view") || "").trim().toLowerCase();
  return VIEW_ALIASES[raw] || "";
}

function queryTabValue() {
  return normalizeTab(safeParams().get("tab") || "");
}

function isLegacyMode() {
  return safeParams().get("legacy") === "1";
}

function sanitizeUrlParams(params) {
  if (!params || typeof params.keys !== "function") return params;
  for (const key of [...params.keys()]) {
    if (!URL_ALLOWED_PARAMS.includes(key)) params.delete(key);
  }
  return params;
}

function sanitizeCurrentUrl() {
  try {
    const { pathname, params, hash } = currentUrlParts();
    const before = params.toString();
    sanitizeUrlParams(params);
    const after = params.toString();
    if (before !== after) {
      replaceUrl(buildUrl(params, pathname, hash));
    }
  } catch {
    // URL sanitising is best-effort.
  }
}

/* Workspace / create mode ------------------------------------------------ */

function replaceUrl(url) {
  try {
    if (globalThis.history && typeof globalThis.history.replaceState === "function") {
      globalThis.history.replaceState(null, "", url);
    }
  } catch {
    // URL syncing is best-effort; view state remains in memory.
  }
}

function currentUrlParts() {
  try {
    const loc = globalThis.location || {};
    const params = new URLSearchParams(loc.search || "");
    return {
      pathname: typeof loc.pathname === "string" && loc.pathname ? loc.pathname : "/",
      params,
      hash: typeof loc.hash === "string" ? loc.hash : "",
    };
  } catch {
    return { pathname: "/", params: new URLSearchParams(""), hash: "" };
  }
}

function buildUrl(params, pathname = "/", hash = "") {
  const query = params.toString();
  return `${pathname}${query ? `?${query}` : ""}${hash}`;
}

function setQueryValues(updates = {}) {
  const { pathname, params, hash } = currentUrlParts();
  for (const [key, value] of Object.entries(updates)) {
    if (value === null || value === undefined || value === "") params.delete(key);
    else params.set(key, String(value));
  }
  sanitizeUrlParams(params);
  replaceUrl(buildUrl(params, pathname, hash));
}

export {
  VIEW_ALIASES, replaceUrl, currentUrlParts, sanitizeUrlParams, buildUrl, setQueryValues,
  queryTabValue, isLegacyMode, safeParams, queryViewValue, sanitizeCurrentUrl,
  queryProjectValue, queryTaskValue, queryApprovalValue,
};

export function createUrls({ readWorkspace }) {
  function workspaceUrl(taskId, approvalId, tab = readWorkspace().workspaceTab) {
    const state = readWorkspace();
    const { pathname, params, hash } = currentUrlParts();
    params.delete("legacy");
    params.delete("view");
    params.delete("step");
    params.delete("scenario");
    params.delete("task");
    params.delete("approval");
    params.delete("tab");
    if (taskId) params.set("task", taskId);
    if (approvalId) params.set("approval", approvalId);
    const tabValue = tabUrlValue(tab);
    if (tabValue) params.set("tab", tabValue);
    if (state.project) params.set("project", state.project);
    sanitizeUrlParams(params);
    return buildUrl(params, pathname, hash);
  }

  function createUrl() {
    const state = readWorkspace();
    const { pathname, params, hash } = currentUrlParts();
    params.delete("legacy");
    params.delete("task");
    params.delete("approval");
    params.delete("tab");
    params.set("view", "create");
    if (state.project) params.set("project", state.project);
    sanitizeUrlParams(params);
    return buildUrl(params, pathname, hash);
  }

  function listUrl() {
    const state = readWorkspace();
    const { pathname, params, hash } = currentUrlParts();
    params.delete("legacy");
    params.delete("task");
    params.delete("approval");
    params.delete("tab");
    params.delete("view");
    params.delete("step");
    params.delete("scenario");
    if (state.project) params.set("project", state.project);
    sanitizeUrlParams(params);
    return buildUrl(params, pathname, hash);
  }

  return { workspaceUrl, listUrl, createUrl };
}
