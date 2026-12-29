import { approvalDeadlineMs } from "../core/workbench.js";
import { wbHumanDeadlineText } from "../panels/common.js";
import { t } from "./language.js";

export function createWorkbenchCountdowns({ readWorkspace, workbenchTask, updateWorkspace }) {
  function syncWorkbenchCountdownDeadlines(task) {
    const state = readWorkspace();
    try {
      const now = Date.now();
      const approvals = new Map(
        (Array.isArray(task && task.approvals) ? task.approvals : [])
          .filter((approval) => approval && approval.approvalId)
          .map((approval) => [String(approval.approvalId), approval])
      );
      for (const node of document.querySelectorAll("[data-wb-countdown]")) {
        const kind = node.getAttribute("data-wb-countdown") || "";
        let approval = null;
        if (kind === "detail") {
          approval = state.currentApproval;
        } else if (kind.startsWith("approval:")) {
          approval = approvals.get(kind.slice("approval:".length)) || null;
        }
        if (!approval) continue;
        const deadline = approvalDeadlineMs(approval, now);
        if (deadline > 0) {
          if (node.getAttribute("data-wb-deadline") !== String(deadline)) {
            node.setAttribute("data-wb-deadline", String(deadline));
            node.removeAttribute("data-wb-expired");
          }
          node.setAttribute("data-approval-id", String(approval.approvalId || ""));
        }
      }
    } catch {
      // Best-effort countdown source sync.
    }
  }

  function updateWorkbenchCountdownsInPlace() {
    const state = readWorkspace();
    try {
      const task = workbenchTask();
      if (!task) return;
      syncWorkbenchCountdownDeadlines(task);
      const now = Date.now();
      let crossed = false;
      for (const node of document.querySelectorAll("[data-wb-countdown]")) {
        const deadline = Number(node.getAttribute("data-wb-deadline") || 0);
        if (!deadline) {
          const text = t("wbApprovalNoExpiry");
          if (node.textContent !== text) node.textContent = text;
          continue;
        }
        const remaining = Math.max(0, Math.ceil((deadline - now) / 1000));
        const text = wbHumanDeadlineText(remaining);
        if (node.textContent !== text) node.textContent = text;
        node.setAttribute("data-wb-remaining-seconds", String(remaining));
        if (remaining <= 0 && node.getAttribute("data-wb-expired") !== "true") {
          node.setAttribute("data-wb-expired", "true");
          crossed = true;
        }
      }
      // An approval just expired: recompute gating/signatures so buttons disable
      // and the rendered state matches the server deadline.
      if (crossed && state.workspace && !state.createMode) updateWorkspace({ force: true });
    } catch {
      // Countdown text is best-effort.
    }
  }

  return { updateWorkbenchCountdownsInPlace };
}
