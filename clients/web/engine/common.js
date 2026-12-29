// Shared DOM, logging, ID, and task/approval helpers. No selected task is cached here.
const createEngineCommon = () => {
  const $ = (id) => document.getElementById(id);

  const APPROVAL_PHASES = new Set(["WAITING_DECISION", "AWAITING_ACCEPTANCE"]);
  const APPROVAL_KIND_PRIORITY = { CORRECTION: 0, FINAL: 1 };
  const SCENARIO_PACK_MAX_TEXT = 512;
  const LOG_LIMIT = 12000;
  const silentErrors = new Map();

  function uuid() {
    if (globalThis.crypto?.randomUUID) {
      return globalThis.crypto.randomUUID();
    }
    return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function freshClientTaskId(previous = "") {
    let next = "";
    do {
      const token = uuid().replace(/[^a-zA-Z0-9]/g, "");
      next = `ui-task-${token.slice(0, 8)}-${token.slice(-8)}`;
    } while (next === previous);
    return next;
  }

  function rotateClientTaskId() {
    const previous = $("clientTaskId").value.trim();
    const next = freshClientTaskId(previous);
    $("clientTaskId").value = next;
    return next;
  }

  function log(message) {
    const output = $("log");
    const stamp = new Date().toLocaleTimeString();
    const next = `[${stamp}] ${message}\n${output.textContent}`;
    output.textContent = next.slice(0, LOG_LIMIT);
  }

  function logOnce(key, message) {
    if (silentErrors.get(key) === message) return;
    silentErrors.set(key, message);
    log(message);
  }

  function clearSilentError(key) {
    silentErrors.delete(key);
  }

  function makeBadge(text, className = "badge") {
    const badge = document.createElement("span");
    badge.className = className;
    badge.textContent = text;
    return badge;
  }

  function pendingApprovals(approvals) {
    return (approvals || []).filter(
      (approval) => approval && approval.state === "PENDING"
    );
  }

  function sortPendingApprovals(approvals) {
    return pendingApprovals(approvals)
      .slice()
      .sort((left, right) => {
        const leftExecutable = left.executable ? 0 : 1;
        const rightExecutable = right.executable ? 0 : 1;
        if (leftExecutable !== rightExecutable) {
          return leftExecutable - rightExecutable;
        }
        return (
          (APPROVAL_KIND_PRIORITY[left.kind] ?? 9) -
          (APPROVAL_KIND_PRIORITY[right.kind] ?? 9)
        );
      });
  }

  function pickPendingApproval(approvals) {
    return sortPendingApprovals(approvals)[0] || null;
  }

  function phaseBadgeClass(phase) {
    if (
      phase === "WAITING_DECISION" ||
      phase === "AWAITING_ACCEPTANCE" ||
      phase === "STOPPING"
    ) {
      return "badge phase attention";
    }
    if (phase === "DONE") return "badge phase done";
    if (["FAILED", "CANCELLED", "BLOCKED"].includes(phase)) {
      return "badge phase warn";
    }
    return "badge phase";
  }

  function hashText(text) {
    let hash = 2166136261;
    for (let index = 0; index < text.length; index += 1) {
      hash ^= text.charCodeAt(index);
      hash = Math.imul(hash, 16777619);
    }
    return (hash >>> 0).toString(16).padStart(8, "0");
  }

  function scenarioBoundText(value, max = SCENARIO_PACK_MAX_TEXT) {
    if (value === null || value === undefined) return "";
    const text = String(value);
    return text.length > max ? `${text.slice(0, max - 3)}…` : text;
  }

  function clampQuorum(value) {
    const number = Number(value);
    return Number.isInteger(number) && number >= 1 && number <= 5 ? number : 1;
  }

  function taskMakerCheckerRequired(task) {
    if (!task || typeof task !== "object") return false;
    if (
      isPlainObject(task.approvalPolicy) &&
      task.approvalPolicy.makerChecker === true
    ) {
      return true;
    }
    return task.makerCheckerRequired === true;
  }

  function taskRequiredApprovals(task) {
    if (!task || typeof task !== "object") return 1;
    const policy = isPlainObject(task.approvalPolicy) ? task.approvalPolicy : {};
    const raw =
      task.requiredApprovals !== undefined
        ? task.requiredApprovals
        : policy.requiredApprovals;
    const number = Number(raw);
    return Number.isInteger(number) && number >= 1 && number <= 5 ? number : 1;
  }

  function summaryItem(label, value) {
    const wrapper = document.createElement("div");
    const key = document.createElement("span");
    key.textContent = `${label}: `;
    const content = document.createElement("code");
    content.textContent = String(value);
    wrapper.append(key, content);
    return wrapper;
  }

  function isPlainObject(value) {
    return Boolean(value) && typeof value === "object" && !Array.isArray(value);
  }

  return {
    $, logOnce, scenarioBoundText, log, isPlainObject, makeBadge, summaryItem,
    clampQuorum, taskMakerCheckerRequired, taskRequiredApprovals, phaseBadgeClass,
    sortPendingApprovals, APPROVAL_PHASES, clearSilentError, hashText,
    pickPendingApproval, rotateClientTaskId, freshClientTaskId,
  };
};
