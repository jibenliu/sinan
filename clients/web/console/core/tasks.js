/*
 * Bounded task-title detail cache. Titles are derived in priority order:
 * issueOrigin.title -> TaskSummary.instructionPreview -> loaded detail
 * goal.instructionRef first line -> bounded detail cache (taskId+rev,
 * concurrency <= 4, visible tabs only) -> clientTaskId or taskId. Stage 2
 * TaskSummary.instructionPreview removes detail fetches for list rows; the
 * cache remains for rows without issue title/preview. No polling fan-out: a
 * cached entry is reused until the task rev changes, and failures are recorded
 * so they are not retried on every tick.
 */

import { cleanText, deriveTaskTitle, taskInstructionTitle, TITLE_MAX } from "./format.js";

export const DETAIL_CACHE_LIMIT = 100;
export const DETAIL_CONCURRENCY = 4;

export function detailKey(taskId, rev) {
  return `${taskId}@${rev === undefined || rev === null ? "" : rev}`;
}

export function createDetailCache({
  loader,
  limit = DETAIL_CACHE_LIMIT,
  concurrency = DETAIL_CONCURRENCY,
} = {}) {
  if (typeof loader !== "function") {
    throw new Error("detail cache requires a loader function");
  }
  if (!Number.isInteger(limit) || limit < 1) {
    throw new Error("detail cache limit must be a positive integer");
  }
  if (!Number.isInteger(concurrency) || concurrency < 1) {
    throw new Error("detail cache concurrency must be a positive integer");
  }
  const entries = new Map();
  let active = 0;
  const pending = [];

  function remember(key, value) {
    if (entries.has(key)) entries.delete(key);
    entries.set(key, value);
    while (entries.size > limit) {
      const oldest = entries.keys().next().value;
      entries.delete(oldest);
    }
  }

  function peek(taskId, rev) {
    return entries.get(detailKey(taskId, rev)) || null;
  }

  function titleFor(task, { knownDetail = null, t = null } = {}) {
    const perTask = knownDetail && knownDetail.taskId === task.taskId ? knownDetail : null;
    const fromDetail = deriveTaskTitle(task, { detail: perTask });
    if (
      fromDetail.source === "issue" ||
      fromDetail.source === "preview" ||
      fromDetail.source === "detail"
    ) {
      return fromDetail;
    }
    const cached = peek(task.taskId, task.rev);
    if (cached && cached.ok) {
      return deriveTaskTitle(task, { cachedTitle: cached.title });
    }
    return fromDetail;
  }

  function enqueue(task) {
    return new Promise((resolve) => {
      const run = async () => {
        active += 1;
        try {
          const detail = await loader(task.taskId);
          const title = taskInstructionTitle(detail);
          const revMatches = !detail || detail.rev === undefined || String(detail.rev) === String(task.rev);
          if (revMatches) {
            remember(detailKey(task.taskId, task.rev), {
              ok: true,
              title: title || "",
              detail: detail || null,
            });
          }
          resolve({ ok: true, title, taskId: task.taskId });
        } catch (error) {
          remember(detailKey(task.taskId, task.rev), {
            ok: false,
            title: "",
            error: error && error.message ? error.message : "detail failed",
          });
          resolve({ ok: false, taskId: task.taskId });
        } finally {
          active -= 1;
          const next = pending.shift();
          if (next) next();
        }
      };
      if (active < concurrency) {
        run();
      } else {
        pending.push(run);
      }
    });
  }

  async function ensure(tasks, { knownDetail = null, hidden = false } = {}) {
    if (hidden) return [];
    const list = Array.isArray(tasks) ? tasks : [];
    const queued = [];
    const seen = new Set();
    for (const task of list) {
      if (!task || typeof task !== "object") continue;
      if (typeof task.taskId !== "string" || !task.taskId) continue;
      const quickTitle = deriveTaskTitle(task).source;
      // Issue titles and TaskSummary.instructionPreview are already complete:
      // never fetch task detail for them (Stage 2 list N+1 removal).
      if (quickTitle === "issue" || quickTitle === "preview") continue;
      if (
        knownDetail &&
        knownDetail.taskId === task.taskId &&
        taskInstructionTitle(knownDetail)
      ) {
        continue;
      }
      const key = detailKey(task.taskId, task.rev);
      if (entries.has(key) || seen.has(key)) continue;
      seen.add(key);
      queued.push(task);
    }
    const results = [];
    let index = 0;
    const workers = [];
    const workerCount = Math.min(concurrency, queued.length);
    for (let worker = 0; worker < workerCount; worker += 1) {
      workers.push(
        (async () => {
          while (index < queued.length) {
            const task = queued[index];
            index += 1;
            results.push(await enqueue(task));
          }
        })()
      );
    }
    await Promise.all(workers);
    return results;
  }

  return {
    titleFor,
    ensure,
    peek,
    size: () => entries.size,
    clear: () => entries.clear(),
    has: (taskId, rev) => entries.has(detailKey(taskId, rev)),
  };
}

export function titleForTask(task, options = {}) {
  const detail =
    options.knownDetail && options.knownDetail.taskId === (task && task.taskId)
      ? options.knownDetail
      : null;
  const cache = options.cache || null;
  const cached = cache ? cache.peek(task.taskId, task.rev) : null;
  if (detail) {
    const derived = deriveTaskTitle(task, { detail });
    if (derived.source === "issue" || derived.source === "detail") return derived;
  }
  if (cached && cached.ok) {
    const derived = deriveTaskTitle(task, { cachedTitle: cached.title });
    if (derived.source === "issue" || derived.source === "cache") return derived;
  }
  return deriveTaskTitle(task, {});
}

export function normalizeTitle(value) {
  return cleanText(value, TITLE_MAX);
}
