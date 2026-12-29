// Task notices and correction guidance on the legacy revision form.
const createLegacyNotices = ({ common, navigation }) => {
  const { $ } = common;
  const { getCurrentTask } = navigation;

  let taskNotice = { taskId: null, kind: null, message: "" };

  function correctionRevisionContext(task) {
    const corrections = (task?.approvals || []).filter(
      (approval) => approval.kind === "CORRECTION"
    );
    const latest = corrections[0] || null;
    if (!latest) return null;
    if (latest.state === "PENDING") {
      return { kind: "pending", approval: latest };
    }
    if (
      latest.state === "DECIDED" &&
      (latest.choice === "REPLAN" || latest.choice === "REQUEST_REVISION")
    ) {
      return { kind: latest.choice, approval: latest };
    }
    return null;
  }

  function showTaskNotice(kind, message) {
    const notice = $("taskNotice");
    if (!notice) return;
    taskNotice = {
      taskId: getCurrentTask()?.taskId || $("taskId").value.trim() || null,
      kind,
      message,
    };
    notice.hidden = false;
    notice.className = `alert ${kind === "error" ? "error" : "success"}`;
    notice.textContent = message;
  }

  function clearTaskNotice() {
    taskNotice = { taskId: null, kind: null, message: "" };
    const notice = $("taskNotice");
    if (!notice) return;
    notice.hidden = true;
    notice.className = "alert success";
    notice.textContent = "";
  }

  function syncTaskNotice(task) {
    if (!taskNotice.taskId) return;
    if (taskNotice.taskId !== task.taskId) {
      clearTaskNotice();
      return;
    }
    // A P3 success notice stays while the new run is still queued, then clears
    // once the node picks the task up. Error notices stay until the next action,
    // reset, retry or task switch.
    if (taskNotice.kind === "success" && task.phase !== "QUEUED") {
      clearTaskNotice();
    }
  }

  function updateRevisionHint(task) {
    const hint = $("revisionHint");
    if (!hint) return;
    const context = correctionRevisionContext(task);
    const parts = [
      `Current task: phase ${task.phase || "UNKNOWN"} · goalVersion ${
        task.goalVersion || "?"
      } · rev ${task.rev || "?"}.`,
    ];
    if (context?.kind === "pending") {
      parts.push(
        `CORRECTION approval ${context.approval.approvalId} is pending; decide it, or revise the goal to supersede it.`
      );
    } else if (context?.kind === "REPLAN") {
      parts.push(
        "Correction choice REPLAN was recorded; revise the goal to queue a new run."
      );
    } else if (context?.kind === "REQUEST_REVISION") {
      parts.push(
        "Correction choice REQUEST_REVISION was recorded; revise the goal to queue a new run."
      );
    } else {
      parts.push("Revise the goal to queue a new run for the next goal version.");
    }
    const expected = $("reviseExpectedTaskRev");
    const parent = $("reviseParentGoalVersion");
    if (
      expected &&
      parent &&
      (expected.value.trim() !== String(task.rev || "") ||
        parent.value.trim() !== String(task.goalVersion || ""))
    ) {
      parts.push(
        "Form rev/goal-version values differ from the current task; use Reset from task to resync."
      );
    }
    hint.textContent = parts.join(" ");
  }

  function getTaskNotice() {
    return taskNotice;
  }

  return {
    updateRevisionHint, correctionRevisionContext, showTaskNotice, getTaskNotice,
    clearTaskNotice, syncTaskNotice,
  };
};
