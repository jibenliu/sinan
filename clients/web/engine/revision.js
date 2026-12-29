// Track the revision baseline, preserve edited fields and submit a goal revision.
const createEngineRevision = ({ notices, common, compiler, navigation, client, tasks }) => {
  const {
    correctionRevisionContext, updateRevisionHint, showTaskNotice, getTaskNotice,
    clearTaskNotice,
  } = notices;
  const { $, log, hashText } = common;
  const { syncCompilerRequirement, resetGoalCompilerState } = compiler;
  const { getCurrentTask, loadTask } = navigation;
  const { api } = client;
  const { loadTasks } = tasks;

  const REVISION_PHASES = new Set(["HOLDING", "WAITING_DECISION"]);
  let revisionBaseline = null;
  let revisionGoalDirty = false;

  function canReviseGoal(task) {
    return Boolean(task && REVISION_PHASES.has(task.phase));
  }

  function suggestedRevisionReason(task) {
    const context = correctionRevisionContext(task);
    if (context?.kind === "REPLAN") {
      return "Replan requested via correction approval";
    }
    if (context?.kind === "REQUEST_REVISION") {
      return "Revision requested via correction approval";
    }
    return "";
  }

  function goalJsonForTask(task) {
    const goal = task?.goal;
    if (!goal || typeof goal !== "object" || Array.isArray(goal)) return "";
    const editable = { ...goal };
    delete editable.digest;
    return JSON.stringify(editable, null, 2);
  }

  const REVISION_FIELDS = [
    {
      key: "parentGoalVersion",
      id: "reviseParentGoalVersion",
      desired: (task) => task.goalVersion || "",
    },
    {
      key: "expectedTaskRev",
      id: "reviseExpectedTaskRev",
      desired: (task) => task.rev || "",
    },
    {
      key: "reason",
      id: "reviseReason",
      desired: (task) => suggestedRevisionReason(task),
    },
    {
      key: "goal",
      id: "reviseGoal",
      desired: (task) => goalJsonForTask(task),
    },
  ];

  function renderGoalRevision(task) {
    const card = $("goalRevisionCard");
    if (!card) return;
    if (!canReviseGoal(task)) {
      card.hidden = true;
      revisionBaseline = null;
      return;
    }
    card.hidden = false;
    const existing =
      revisionBaseline && revisionBaseline.taskId === task.taskId
        ? revisionBaseline
        : null;
    if (existing === null && revisionBaseline !== null) {
      revisionGoalDirty = false;
    }
    const nextBaseline = { taskId: task.taskId };
    for (const field of REVISION_FIELDS) {
      const input = $(field.id);
      if (!input) continue;
      const desired = field.desired(task);
      const edited =
        existing !== null &&
        (input.value !== existing[field.key] ||
          (field.key === "goal" && revisionGoalDirty));
      if (existing === null || !edited) {
        input.value = desired;
        nextBaseline[field.key] = desired;
      } else {
        nextBaseline[field.key] = existing[field.key];
      }
    }
    revisionBaseline = nextBaseline;
    updateRevisionHint(task);
    syncCompilerRequirement(task);
  }

  function resetRevisionForm() {
    if (!getCurrentTask()) {
      showTaskNotice("error", "Load a task before resetting the revision form.");
      return;
    }
    revisionBaseline = null;
    revisionGoalDirty = false;
    if (getTaskNotice().kind === "error") clearTaskNotice();
    renderGoalRevision(getCurrentTask());
    log("Revision form reset from the current task.");
  }

  function goalRevisionIdempotencyKey(
    taskId,
    expectedTaskRev,
    parentGoalVersion,
    reason,
    goal
  ) {
    const payload = JSON.stringify({
      expectedTaskRev,
      parentGoalVersion,
      reason,
      goal,
    });
    return `ui-goal:${taskId}:${expectedTaskRev}:${parentGoalVersion}:${payload.length}:${hashText(payload)}`;
  }

  async function reviseGoal() {
    if (!getCurrentTask()) {
      showTaskNotice("error", "Load a task before revising its goal.");
      return;
    }
    const taskId = getCurrentTask().taskId;
    const expectedTaskRev = $("reviseExpectedTaskRev").value.trim();
    const parentGoalVersion = $("reviseParentGoalVersion").value.trim();
    const reason = $("reviseReason").value.trim();
    let goal;
    try {
      goal = JSON.parse($("reviseGoal").value);
    } catch (error) {
      const message = `Goal JSON is invalid: ${error.message}`;
      showTaskNotice("error", message);
      log(`Goal revision failed: ${message}`);
      return;
    }
    if (!goal || typeof goal !== "object" || Array.isArray(goal)) {
      const message = "Goal JSON must be an object.";
      showTaskNotice("error", message);
      log(`Goal revision failed: ${message}`);
      return;
    }
    if (!/^\d+$/.test(expectedTaskRev)) {
      const message = "Expected task rev must be a non-negative integer.";
      showTaskNotice("error", message);
      log(`Goal revision failed: ${message}`);
      return;
    }
    if (!parentGoalVersion) {
      const message = "Parent goal version is required.";
      showTaskNotice("error", message);
      log(`Goal revision failed: ${message}`);
      return;
    }
    if (!reason) {
      const message = "A reason is required to revise the goal.";
      showTaskNotice("error", message);
      log(`Goal revision failed: ${message}`);
      return;
    }
    try {
      const result = await api(
        `/v1/tasks/${encodeURIComponent(taskId)}/goals`,
        {
          method: "POST",
          body: {
            expectedTaskRev,
            parentGoalVersion,
            goal,
            reason,
          },
          idempotencyKey: goalRevisionIdempotencyKey(
            taskId,
            expectedTaskRev,
            parentGoalVersion,
            reason,
            goal
          ),
        }
      );
      revisionBaseline = null;
      revisionGoalDirty = false;
      resetGoalCompilerState();
      log(
        `Goal revised: goal v${result.goalVersion} (task rev ${result.taskRev}), phase ${result.phase}, command ${result.commandId}.`
      );
      await loadTask({ silent: true });
      await loadTasks({ silent: true });
      showTaskNotice(
        "success",
        `Goal revised to v${result.goalVersion} (task rev ${result.taskRev}). Phase ${result.phase}; new run command ${result.commandId} queued.`
      );
    } catch (error) {
      const code = error.code || "";
      let message;
      if (code === "REV_CONFLICT") {
        message =
          "Conflict (REV_CONFLICT): the task revision changed since it was loaded. The task has been refreshed; check the rev and goal version, then retry.";
      } else if (code === "GOAL_VERSION_CONFLICT") {
        message =
          "Conflict (GOAL_VERSION_CONFLICT): parentGoalVersion is not the current goal version. The task has been refreshed; reset the form and retry.";
      } else if (code === "INVALID_TASK_STATE") {
        message =
          "Goal revision is only allowed while the task is HOLDING or WAITING_DECISION (INVALID_TASK_STATE).";
      } else if (code === "KEY_REUSED") {
        message =
          "Conflict (KEY_REUSED): the idempotency key was reused with a different payload. Reset the form and retry.";
      } else if (code === "FORBIDDEN") {
        message = "Not authorized to revise this task's goal (FORBIDDEN).";
      } else {
        message = `Goal revision failed: ${error.message}`;
      }
      showTaskNotice("error", message);
      log(`Goal revision failed: ${message}`);
      if (
        code === "REV_CONFLICT" ||
        code === "GOAL_VERSION_CONFLICT" ||
        code === "INVALID_TASK_STATE"
      ) {
        await loadTask({ silent: true });
        await loadTasks({ silent: true });
      }
    }
  }

  function resetRevisionForTask() {
    revisionGoalDirty = false;
    resetGoalCompilerState();
  }

  function markRevisionEdited() {
    revisionGoalDirty = true;
  }

  return {
    resetRevisionForTask, renderGoalRevision, reviseGoal, resetRevisionForm,
    markRevisionEdited,
  };
};
