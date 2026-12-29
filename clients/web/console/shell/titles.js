import { cleanText } from "../core/format.js";
import { createDetailCache, titleForTask } from "../core/tasks.js";
import { isHidden } from "./session.js";

export function createTaskTitles({ bridge, readView, renderView }) {
  let detailPending = false;

  function initializeTitleCache() {
    detailCache = createDetailCache({
      loader: (taskId) => bridge.api(`/v1/tasks/${encodeURIComponent(taskId)}`),
    });
  }

  let detailCache = null;

  function detailTaskFor(rows) {
    const state = readView();
    const known = state.currentTask;
    const taskIds = new Set();
    for (const row of rows) {
      if (row && row.taskId) taskIds.add(row.taskId);
    }
    const tasks = state.tasks.filter((task) => taskIds.has(task.taskId));
    return { known, tasks };
  }

  function needsTitleTask(row) {
    const state = readView();
    if (row && row.task) return row.task;
    const base =
      state.tasks.find((task) => task && task.taskId === row.taskId) || {
        taskId: row.taskId,
        rev: row.taskRev,
        clientTaskId: "",
        issueOrigin: null,
      };
    if (!base.issueOrigin && row.issueOrigin) {
      return { ...base, issueOrigin: row.issueOrigin };
    }
    return base;
  }

  function resolveRowTitle(task, fallbackId = "") {
    const state = readView();
    const derived = titleForTask(task, {
      knownDetail: state.currentTask,
      cache: detailCache,
    });
    if (derived.title) return derived;
    const id = cleanText(fallbackId || (task && task.taskId) || "", 80);
    return { title: id, source: "id" };
  }

  function ensureTitles(tasks, { knownDetail = null, hidden = false } = {}) {
    if (!detailCache || detailPending) return Promise.resolve(false);
    detailPending = true;
    return detailCache
      .ensure(tasks, { knownDetail, hidden })
      .then((results) => {
        detailPending = false;
        return results.some((entry) => entry && entry.ok);
      })
      .catch(() => {
        detailPending = false;
        return false;
      });
  }

  function scheduleTitlesForView() {
    const state = readView();
    if (!detailCache || isHidden()) return;
    let tasks = [];
    if (["needs", "tasks", "progress", "done"].includes(state.view)) {
      const rows = state.needsRows.map((row) => needsTitleTask(row));
      const combined = [...state.tasks, ...rows];
      const unique = new Map();
      for (const task of combined) {
        if (task && task.taskId && !unique.has(task.taskId)) unique.set(task.taskId, task);
      }
      tasks = [...unique.values()];
    } else {
      return;
    }
    if (!tasks.length) return;
    const before = tasks
      .map((task) => `${task.taskId}:${resolveRowTitle(task).title}`)
      .join("|");
    ensureTitles(tasks, { knownDetail: state.currentTask, hidden: isHidden() }).then(
      (changed) => {
        if (!changed) return;
        const after = tasks
          .map((task) => `${task.taskId}:${resolveRowTitle(task).title}`)
          .join("|");
        if (after !== before) renderView();
      }
    );
  }

  return { resolveRowTitle, needsTitleTask, scheduleTitlesForView, initializeTitleCache };
}
