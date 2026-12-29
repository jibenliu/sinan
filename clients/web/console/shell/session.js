// Select shell and workbench inputs from the current bridge snapshot.

import { cleanText } from "../core/format.js";
import { t } from "./language.js";

function isHidden() {
  try {
    if (typeof document !== "undefined" && document.hidden === true) return true;
    if (
      typeof document !== "undefined" &&
      document.visibilityState === "hidden"
    ) {
      return true;
    }
  } catch {
    return false;
  }
  return false;
}

function roleApprover(identity) {
  const roles = Array.isArray(identity && identity.roles) ? identity.roles : [];
  return roles.some(
    (role) => role === "approver" || (typeof role === "string" && role.endsWith(":approver"))
  );
}

function roleSourceLabel(source) {
  if (source === "header") return t("roleSourceHeader");
  if (source === "groups") return t("roleSourceGroups");
  return t("roleSourceNone");
}

export { isHidden, roleSourceLabel, roleApprover };

export function createTaskSelectors({ bridge, readWorkspace, readTaskList }) {
  function currentActorValue() {
    try {
      return bridge ? bridge.getActor() || "" : "";
    } catch {
      return "";
    }
  }

  function currentProjectValue() {
    const state = readWorkspace();
    try {
      return bridge ? bridge.getProject() || state.project : state.project;
    } catch {
      return state.project;
    }
  }

  function workspaceTaskId() {
    const state = readWorkspace();
    const workspaceTask = (state.workspace && state.workspace.taskId) || "";
    if (workspaceTask) return workspaceTask;
    return (state.currentTask && state.currentTask.taskId) || "";
  }

  function workspaceApprovalId() {
    const state = readWorkspace();
    const workspaceApproval = (state.workspace && state.workspace.approvalId) || "";
    if (workspaceApproval) return workspaceApproval;
    return (state.currentApproval && state.currentApproval.approvalId) || "";
  }

  function scenarioLabelFor(task) {
    const id =
      (task && typeof task.scenarioPackId === "string" && task.scenarioPackId.trim()) ||
      (task &&
        task.scenarioPack &&
        typeof task.scenarioPack.id === "string" &&
        task.scenarioPack.id.trim()) ||
      "";
    if (!id) return "";
    const version =
      (task && typeof task.scenarioPackVersion === "string" && task.scenarioPackVersion.trim()) ||
      (task &&
        task.scenarioPack &&
        typeof task.scenarioPack.version === "string" &&
        task.scenarioPack.version.trim()) ||
      "";
    let name = id;
    try {
      const packs = bridge ? bridge.getScenarioPacks().items || [] : [];
      const found = packs.find((pack) => pack && pack.id === id);
      if (found && found.name) name = cleanText(found.name, 64);
    } catch {
      // Catalog is advisory for display; fall back to pack id.
    }
    return `${name}${version ? `@${cleanText(version, 32)}` : ""}`;
  }

  /* Stage 3A native workbench ------------------------------------------------ */

  function workbenchTask() {
    const state = readWorkspace();
    if (!state.workspace || state.createMode || state.workspace.invalid) return null;
    const task = state.currentTask;
    if (!task || !task.taskId) return null;
    if (state.workspace.taskId && task.taskId !== state.workspace.taskId) return null;
    return task;
  }

  function wbTaskListRow(taskId) {
    const tasks = readTaskList();
    return (Array.isArray(tasks) ? tasks : []).find(
      (item) => item && item.taskId === taskId
    ) || null;
  }

  return { scenarioLabelFor, workbenchTask, wbTaskListRow };
}
