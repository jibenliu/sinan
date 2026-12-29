/*
 * Pure formatting, safe text, title fallback, grouping and Needs-you helpers.
 * No DOM or storage access here so Node tests can exercise every branch.
 */
import { humanCountdownParts } from "./defaultview.js";

const CONTROL_CHARS = /[\u0000-\u001f\u007f]+/g;
export const TITLE_MAX = 200;
export const TIME_MAX = 64;
const ISSUE_REPO_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

export function cleanText(value, limit = 200) {
  if (typeof value !== "string") return "";
  const cleaned = value.replace(CONTROL_CHARS, " ").replace(/\s+/g, " ").trim();
  if (!cleaned) return "";
  if (cleaned.length <= limit) return cleaned;
  return `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

export function firstLine(value, limit = TITLE_MAX) {
  if (typeof value !== "string") return "";
  const lines = value
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line) => line.replace(CONTROL_CHARS, " ").replace(/\s+/g, " ").trim())
    .filter(Boolean);
  if (!lines.length) return "";
  return cleanText(lines[0], limit);
}

export function safeDeepLinkId(value, { project = false } = {}) {
  if (typeof value !== "string" || !value) return "";
  if (value.includes("..")) return "";
  const pattern = project
    ? /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/
    : /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
  return pattern.test(value) ? value : "";
}

export function formatTime(value) {
  if (typeof value !== "string" || !value.trim()) return "";
  const raw = value.trim();
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return cleanText(raw, TIME_MAX);
  try {
    return `${new Intl.DateTimeFormat("sv-SE", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone: "UTC",
    }).format(parsed)} UTC`;
  } catch {
    return `${parsed.toISOString().slice(0, 16).replace("T", " ")} UTC`;
  }
}

export function timeLabel(task, t) {
  const updated = formatTime(task && task.updatedAt);
  if (updated) return `${t("updatedLabel")} ${updated}`;
  const created = formatTime(task && task.createdAt);
  if (created) return `${t("createdLabel")} ${created}`;
  return t("timeUnknown");
}

export function issueOriginOf(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const provider =
    typeof raw.provider === "string" ? raw.provider.trim().toLowerCase() : "";
  if (provider !== "github") return null;
  const repo = typeof raw.repo === "string" ? raw.repo.trim() : "";
  const repoText = cleanText(repo, 128);
  const number = raw.issueNumber;
  const numberIsInt =
    typeof number === "number" && Number.isInteger(number) && number > 0;
  const numberText = numberIsInt
    ? String(number)
    : cleanText(
        number === undefined || number === null ? "" : String(number),
        32
      );
  if (!repoText && !numberText) return null;
  const title = cleanText(raw.title, 300);
  const expected =
    repoText && ISSUE_REPO_PATTERN.test(repo) && numberIsInt
      ? `https://github.com/${repo}/issues/${number}`
      : "";
  const rawUrl = typeof raw.issueUrl === "string" ? raw.issueUrl : "";
  const linkable = Boolean(expected && rawUrl === expected);
  return {
    repo: repoText || "unknown/repo",
    numberText: numberText || "?",
    title,
    linkable,
    url: linkable ? expected : "",
  };
}

export function taskInstructionTitle(detail) {
  if (!detail || typeof detail !== "object") return "";
  if (detail.acceptanceRequirement) return firstLine(detail.acceptanceRequirement, TITLE_MAX);
  const goal = detail.goal;
  if (!goal || typeof goal !== "object") return "";
  return firstLine(goal.instructionRef, TITLE_MAX);
}

export function deriveTaskTitle(task, { detail = null, cachedTitle = "" } = {}) {
  if (!task || typeof task !== "object") return { title: "", source: "none" };
  const issue = issueOriginOf(task.issueOrigin);
  if (issue && issue.title) {
    return { title: issue.title, source: "issue" };
  }
  // Acceptance goals store a reference, while the task carries the original requirement.
  if (detail?.acceptanceRequirement || task.acceptanceRequirement) {
    const title = firstLine(detail?.acceptanceRequirement || task.acceptanceRequirement, TITLE_MAX);
    if (title) return { title, source: "detail" };
  }
  // TaskSummary additive field (Stage 2): first line of the current goal
  // instruction, already bounded by the coordinator; no detail fetch needed.
  const preview = cleanText(task.instructionPreview, TITLE_MAX);
  if (preview) return { title: preview, source: "preview" };
  const detailTitle = taskInstructionTitle(detail);
  if (detailTitle) return { title: detailTitle, source: "detail" };
  const cached = cleanText(cachedTitle, TITLE_MAX);
  if (cached) return { title: cached, source: "cache" };
  const fallback =
    cleanText(task.clientTaskId, 80) || cleanText(task.taskId, 80) || "";
  return { title: fallback, source: fallback ? "id" : "none" };
}

export function groupForTask(task, { needsYouTaskIds = null } = {}) {
  if (!task || typeof task !== "object") return "progress";
  const phase = String(task.phase || "").toUpperCase();
  if (["DONE", "CANCELLED", "FAILED"].includes(phase)) return "done";
  if (needsYouTaskIds && needsYouTaskIds.has(task.taskId)) return "needs";
  if (task.pendingApprovalExecutable === true) return "needs";
  return "progress";
}

export function groupTasks(tasks, options = {}) {
  const groups = { needs: [], progress: [], done: [] };
  for (const task of Array.isArray(tasks) ? tasks : []) {
    if (!task || typeof task !== "object") continue;
    groups[groupForTask(task, options)].push(task);
  }
  return groups;
}

export function pendingBadgeText(task, t) {
  const count = task && task.pendingApprovalCount;
  if (typeof count !== "number" || count <= 0) return "";
  if (count === 1) {
    const kind = Array.isArray(task.pendingApprovalKinds)
      ? task.pendingApprovalKinds[0] || "approval"
      : "approval";
    if (kind === "CORRECTION") return t("badgeReviewChanges");
    if (kind === "FINAL") return t("badgeReviewResult");
    return t("badgePending", { count });
  }
  return t("badgePending", { count });
}

export function makerCheckerBadgeText(task, t) {
  if (!task || typeof task !== "object") return "";
  const policy =
    task.approvalPolicy && typeof task.approvalPolicy === "object"
      ? task.approvalPolicy
      : {};
  const maker =
    policy.makerChecker === true || task.makerCheckerRequired === true;
  if (!maker) return "";
  const raw =
    task.requiredApprovals !== undefined
      ? task.requiredApprovals
      : policy.requiredApprovals;
  const required = Number.isInteger(Number(raw)) && Number(raw) >= 1
    ? Math.min(5, Number(raw))
    : 1;
  return required > 1
    ? t("badgeMakerChecker", { count: required })
    : t("badgeMakerCheckerSingle");
}

export function isActionableQueueItem(item, { generatedAt = "", task = null } = {}) {
  if (!item || typeof item !== "object") return false;
  if (item.state && item.state !== "PENDING") return false;
  const taskId = safeDeepLinkId(item.taskId);
  const approvalId = safeDeepLinkId(item.approvalId);
  if (!taskId || !approvalId) return false;
  const remaining = Number(item.remainingSeconds);
  if (Number.isFinite(remaining) && remaining <= 0) return false;
  if (item.expiresAt && generatedAt) {
    const expires = Date.parse(item.expiresAt);
    const basis = Date.parse(generatedAt);
    if (Number.isFinite(expires) && Number.isFinite(basis) && expires <= basis) {
      return false;
    }
  }
  if (task && task.pendingApprovalExecutable === false) {
    const ids = Array.isArray(task.pendingApprovalIds)
      ? task.pendingApprovalIds
      : [];
    if (ids.includes(approvalId)) return false;
  }
  return true;
}

export function buildNeedsYou(overview, tasks, { generatedAt = "" } = {}) {
  const queue =
    overview && Array.isArray(overview.queue) ? overview.queue.slice() : [];
  const byId = new Map();
  for (const task of Array.isArray(tasks) ? tasks : []) {
    if (task && task.taskId) byId.set(task.taskId, task);
  }
  const rows = [];
  const seen = new Set();
  for (const item of queue) {
    if (!isActionableQueueItem(item, { generatedAt, task: byId.get(item.taskId) })) {
      continue;
    }
    const key = `${item.taskId}:${item.approvalId}`;
    if (seen.has(key)) continue;
    seen.add(key);
    rows.push({ ...item, task: byId.get(item.taskId) || null });
  }
  return rows;
}

export function needsYouTaskIds(rows) {
  const ids = new Set();
  for (const row of Array.isArray(rows) ? rows : []) {
    if (row && row.taskId && safeDeepLinkId(row.taskId)) ids.add(row.taskId);
  }
  return ids;
}

export function queueApprovalCount(rows) {
  return Array.isArray(rows) ? rows.length : 0;
}

export function boundedCount(value, fallback = 0) {
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? Math.trunc(number) : fallback;
}

export function quorumText(item, t) {
  if (!item || typeof item !== "object") return "";
  const required = boundedCount(item.requiredApprovals, 1) || 1;
  const count = boundedCount(item.decisionCount, 0);
  if (required <= 1 && count === 0) return "";
  return t("needsYouQuorum", { count, required });
}

export function remainingText(item, t) {
  const remaining = Number(item && item.remainingSeconds);
  if (!Number.isFinite(remaining)) return "";
  if (remaining <= 0) return t("needsYouExpired");
  // Human countdown only (Stage 8): same format as the decision card; no raw
  // seconds anywhere in the default layer.
  const parts = humanCountdownParts(remaining);
  if (parts.kind === "ltmin") return t("wbDeadlineLtMin");
  if (parts.kind === "minutes") return t("wbDeadlineMin", { count: String(parts.count) });
  if (parts.kind === "hours") return t("wbDeadlineHour", { count: String(parts.count) });
  return t("needsYouExpired");
}
