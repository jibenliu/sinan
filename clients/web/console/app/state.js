/*
 * Console application state and read-only view snapshots shared by the
 * lifecycle, controller-wiring, event, history and boot modules. `main.js`
 * remains the entry module; this module only owns the mutable state object,
 * its readers and the boot flag.
 */

export const bridge = globalThis.ACBridge;

export const state = {
  locale: "en",
  langOverride: "",
  themePref: "system",
  themeOverride: "",
  systemTheme: "light",
  view: "needs",
  returnView: "needs",
  continuation: null,
  project: "",
  projectSwitching: false,
  actor: "",
  identity: { mode: "dev", roles: [], projects: [], rolesSource: "none", groupRolePrefix: null },
  tasks: [],
  tasksPage: { nextCursor: "", hasMore: false },
  overview: { data: null, error: null, loading: true, attempted: false, projectId: "" },
  needsRows: [],
  nodes: { status: "idle", project: "", items: [], error: "", loadedAt: 0 },
  currentTask: null,
  currentApproval: null,
  workspace: null,
  workspaceTab: "overview",
  createMode: false,
  autoRefresh: true,
  approverQueue: false,
  connection: "checking",
  loadingTasks: true,
  loadingOverview: true,
  storageAvailable: true,
  refreshing: false,
  lastSnapshotKey: "",
  lastWorkspaceKey: "",
  lastFocusAction: null,
  loadingMore: false,
};

let booted = false;

export function takeContinuation() {
  const pending = state.continuation;
  state.continuation = null;
  return pending?.actor === state.actor && pending?.project === state.project ? pending.text : "";
}

export function readWorkspace() {
  const { workspace, workspaceTab, createMode, currentTask, currentApproval, project, actor, deepLinkNoticeDismissed } = state;
  return { workspace, workspaceTab, createMode, currentTask, currentApproval, project, actor, deepLinkNoticeDismissed };
}

export function invalidateWorkspace() {
  state.lastWorkspaceKey = "";
}

export function selectWorkspaceApproval(id) {
  state.workspace.approvalId = id;
}

export function activateWorkspaceTab(tab) {
  state.workspaceTab = tab;
}

export function readTaskList() {
  return state.tasks;
}

export function readConnection() {
  return state.connection;
}

export function isBooted() {
  return booted;
}

export function dismissDeepLinkNotice() {
  state.deepLinkNoticeDismissed = true;
}

export function readView() {
  const {
    view, tasks, tasksPage, nodes, overview, needsRows, loadingMore, loadingTasks, loadingOverview,
    themePref, systemTheme, autoRefresh, approverQueue, storageAvailable, connection, refreshing, identity,
  } = state;
  return {
    ...readWorkspace(),
    view, tasks, tasksPage, nodes, overview, needsRows, loadingMore, loadingTasks, loadingOverview,
    themePref, systemTheme, autoRefresh, approverQueue, storageAvailable, connection, refreshing, identity,
  };
}

export function markBooted() {
  booted = true;
}
