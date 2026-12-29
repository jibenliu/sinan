// Own the node and task lists, their pagination and approver queue.
const createLegacyTasks = ({ common, client, scenarios, navigation, issues }) => {
  const {
    $, log, makeBadge, taskMakerCheckerRequired, scenarioBoundText,
    taskRequiredApprovals, phaseBadgeClass, sortPendingApprovals, APPROVAL_PHASES,
    clearSilentError, logOnce,
  } = common;
  const { api, actor, hasApproverRole } = client;
  const { scenarioPackForOrigin, scenarioRiskClass } = scenarios;
  const { getCurrentTask, loadTask } = navigation;
  const { normalizeIssueOrigin, issueOriginListBadge } = issues;

  let taskListLoadSeq = 0;
  let lastTaskListItems = [];
  let lastTaskListPage = { nextCursor: "", hasMore: false };
  let taskListQueueMode = false;
  let taskListQueueProjectId = "";

  function renderNodes(nodes) {
    const container = $("nodes");
    container.replaceChildren();
    if (!nodes.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "No nodes registered for this project.";
      container.appendChild(empty);
      return;
    }
    for (const node of nodes) {
      const row = document.createElement("div");
      row.className = "node";
      const info = document.createElement("div");
      info.className = "node-info";
      const name = document.createElement("strong");
      name.textContent = node.nodeId;
      const details = document.createElement("small");
      details.textContent = `${node.capabilityRef} · ${node.lastSeen}`;
      info.append(name, document.createElement("br"), details);
      const use = document.createElement("button");
      use.type = "button";
      use.textContent = "Use node";
      use.addEventListener("click", () => {
        $("nodeId").value = node.nodeId;
        log(`Selected node ${node.nodeId}`);
      });
      row.append(info, use);
      container.appendChild(row);
    }
  }

  async function loadNodes() {
    try {
      const project = encodeURIComponent($("projectId").value || "P9");
      // Node list defaults unfiltered: filters are sent only after an explicit
      // harness filter is chosen (never an implicit codex filter).
      const params = new URLSearchParams();
      const harnessFilter = $("nodeHarness").value.trim();
      if (harnessFilter) {
        params.set("harness", harnessFilter);
        if ($("requiredMode").value) {
          params.set("requiredMode", $("requiredMode").value);
        }
      }
      const suffix = params.toString() ? `?${params}` : "";
      const result = await api(`/v1/projects/${project}/nodes${suffix}`);
      renderNodes(result.nodes || []);
      log(`Loaded ${(result.nodes || []).length} node(s).`);
    } catch (error) {
      log(`Load nodes failed: ${error.message}`);
    }
  }

  function pendingBadge(task) {
    const count = task.pendingApprovalCount;
    if (count === null || count === undefined) {
      return makeBadge("approvals unavailable", "badge muted");
    }
    if (!count) return makeBadge("0 pending", "badge muted");
    const kinds = [...new Set(task.pendingApprovalKinds || [])];
    const label =
      count === 1
        ? `1 pending ${kinds[0] || "approval"}`
        : `${count} pending approvals${kinds.length ? ` (${kinds.join("/")})` : ""}`;
    return makeBadge(
      task.pendingApprovalExecutable ? `Action needed: ${label}` : label,
      `badge ${task.pendingApprovalExecutable ? "pending-action" : "pending"}`
    );
  }

  function renderTaskListSummary(tasks) {
    const summary = $("taskListSummary");
    if (!summary) return;
    const prefix = taskListQueueMode ? "Approver queue: " : "";
    if (!tasks.length) {
      summary.textContent = `${prefix}no tasks loaded.`;
      return;
    }
    const awaiting = tasks.filter(
      (task) => (task.pendingApprovalCount || 0) > 0
    ).length;
    const pending = tasks.reduce(
      (total, task) => total + (task.pendingApprovalCount || 0),
      0
    );
    const makerCount = tasks.filter(taskMakerCheckerRequired).length;
    const makerSuffix = makerCount
      ? ` · ${makerCount} maker-checker`
      : "";
    summary.textContent = `${prefix}${
      awaiting
      ? `${tasks.length} task(s) · ${awaiting} awaiting approval · ${pending} pending`
      : `${tasks.length} task(s) · no pending approvals`
    }${makerSuffix}`;
  }

  function scenarioListBadge(task) {
    const id =
      task && typeof task.scenarioPackId === "string"
        ? task.scenarioPackId.trim()
        : "";
    if (!id) return null;
    const version =
      typeof task.scenarioPackVersion === "string"
        ? task.scenarioPackVersion.trim()
        : "";
    const catalog = scenarioPackForOrigin(id);
    const riskLevel = catalog
      ? catalog.riskLevel
      : typeof task.scenarioPackRiskLevel === "string"
        ? task.scenarioPackRiskLevel
        : "";
    const name = catalog ? catalog.name : id;
    const label = `${scenarioBoundText(name, 64)}${
      version ? `@${scenarioBoundText(version, 32)}` : ""
    }`;
    const badge = makeBadge(
      `Scenario: ${label}`,
      scenarioRiskClass(riskLevel)
    );
    badge.dataset.scenarioPackId = id;
    badge.dataset.scenarioPackVersion = version;
    badge.dataset.riskLevel = riskLevel;
    return badge;
  }

  function makerCheckerListBadge(task) {
    if (!taskMakerCheckerRequired(task)) return null;
    const required = taskRequiredApprovals(task);
    const badge = makeBadge(
      required > 1 ? `maker-checker ×${required}` : "maker-checker",
      "badge policy"
    );
    badge.dataset.makerCheckerRequired = "true";
    badge.dataset.requiredApprovals = String(required);
    badge.setAttribute(
      "title",
      required > 1
        ? `Maker-checker quorum: ${required} distinct authorized approvers must approve; the creator cannot self-approve.`
        : "Maker-checker approval policy: a different authorized approver must decide; the creator cannot self-approve."
    );
    badge.setAttribute(
      "aria-label",
      required > 1
        ? `maker-checker required: ${required} approvals required`
        : "maker-checker required"
    );
    return badge;
  }

  function renderTaskList(tasks) {
    const container = $("taskList");
    lastTaskListItems = Array.isArray(tasks) ? tasks.slice() : [];
    container.replaceChildren();
    renderTaskListSummary(tasks);
    if (!tasks.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = taskListQueueMode
        ? "No tasks in the approver queue."
        : "No tasks for this project and actor.";
      container.appendChild(empty);
      return;
    }
    for (const task of tasks) {
      const pendingCount = task.pendingApprovalCount || 0;
      const hasPending = pendingCount > 0;
      const selected = getCurrentTask()?.taskId === task.taskId;
      const row = document.createElement("div");
      row.className =
        "node task-row" +
        (hasPending ? " attention" : "") +
        (selected ? " selected" : "");
      row.dataset.taskId = task.taskId;
      row.dataset.phase = task.phase || "";
      row.dataset.pendingApprovals = String(pendingCount);
      row.dataset.scenarioPackId = task.scenarioPackId || "";
      row.dataset.scenarioPackVersion = task.scenarioPackVersion || "";
      row.dataset.makerCheckerRequired = taskMakerCheckerRequired(task)
        ? "true"
        : "false";
      row.dataset.requiredApprovals = String(taskRequiredApprovals(task));
      row.dataset.creator = task.creator || "";
      const rowIssueOrigin = normalizeIssueOrigin(task.issueOrigin);
      row.dataset.issueLinked = rowIssueOrigin
        ? rowIssueOrigin.linkable
          ? "true"
          : "false"
        : "";
      row.dataset.issueRepo = rowIssueOrigin ? rowIssueOrigin.repo : "";
      row.dataset.issueNumber = rowIssueOrigin ? rowIssueOrigin.numberText : "";
      const info = document.createElement("div");
      info.className = "node-info";
      const title = document.createElement("strong");
      title.textContent = task.taskId;
      const badges = document.createElement("div");
      badges.className = "row-badges";
      const scenarioBadge = scenarioListBadge(task);
      const makerCheckerBadge = makerCheckerListBadge(task);
      const issueBadge = issueOriginListBadge(task.issueOrigin);
      badges.append(
        makeBadge(`phase ${task.phase || "UNKNOWN"}`, phaseBadgeClass(task.phase)),
        pendingBadge(task)
      );
      if (scenarioBadge) badges.appendChild(scenarioBadge);
      if (makerCheckerBadge) badges.appendChild(makerCheckerBadge);
      if (issueBadge) badges.appendChild(issueBadge);
      const details = document.createElement("small");
      const creatorText =
        taskListQueueMode && task.creator && task.creator !== actor()
          ? ` · by ${scenarioBoundText(task.creator, 64)}`
          : "";
      details.textContent = `${task.projectId} · goal v${
        task.goalVersion || "?"
      } · rev ${task.rev} · ${task.clientTaskId}${creatorText}`;
      info.append(title, badges, details);
      const actions = document.createElement("div");
      actions.className = "node-actions";
      if (hasPending) {
        const review = document.createElement("button");
        review.type = "button";
        review.className = "primary";
        review.textContent = "Review approval";
        review.addEventListener("click", () => {
          $("taskId").value = task.taskId;
          if (
            Array.isArray(task.pendingApprovalIds) &&
            task.pendingApprovalIds.length
          ) {
            $("approvalId").value = task.pendingApprovalIds[0];
          }
          loadTask();
        });
        actions.appendChild(review);
      }
      const open = document.createElement("button");
      open.type = "button";
      open.textContent = "Open";
      open.addEventListener("click", () => {
        $("taskId").value = task.taskId;
        loadTask();
      });
      actions.appendChild(open);
      row.append(info, actions);
      container.appendChild(row);
    }
  }

  // The task list endpoint has no approval fields. Pending approvals are only
  // actionable in WAITING_DECISION (CORRECTION) and AWAITING_ACCEPTANCE (FINAL),
  // so enrich just those rows from task detail instead of polling every task.
  async function attachPendingApprovals(task) {
    if (typeof task.pendingApprovalCount === "number") {
      // Stage 2 TaskSummary.pendingApprovalCount: use the summary count directly
      // and never fan out to task detail just for the list. When no approval
      // rows/kinds/executable flag are present, leave executable unknown (null)
      // rather than claiming the approval is or is not actionable.
      const pending = sortPendingApprovals(task.pendingApprovals || []);
      const pendingCount = Number(task.pendingApprovalCount);
      const hasExecutableSignal =
        typeof task.pendingApprovalExecutable === "boolean" ||
        pending.length > 0;
      // Zero pending approvals is definitively not executable; a positive
      // summary-only count has unknown executability until task detail loads.
      const executable =
        Number.isFinite(pendingCount) && pendingCount <= 0
          ? false
          : hasExecutableSignal
            ? pending.length > 0
              ? pending.some((approval) => approval.executable)
              : task.pendingApprovalExecutable === true
            : null;
      return {
        ...task,
        pendingApprovalIds: pending.map((approval) => approval.approvalId),
        pendingApprovalKinds: pending.map((approval) => approval.kind),
        pendingApprovalExecutable: executable,
      };
    }
    if (!APPROVAL_PHASES.has(task.phase)) {
      return {
        ...task,
        pendingApprovalCount: 0,
        pendingApprovalIds: [],
        pendingApprovalKinds: [],
        pendingApprovalExecutable: false,
      };
    }
    try {
      const detail = await api(`/v1/tasks/${encodeURIComponent(task.taskId)}`);
      const pending = sortPendingApprovals(detail.approvals);
      return {
        ...task,
        phase: detail.phase || task.phase,
        rev: detail.rev || task.rev,
        pendingApprovalCount: pending.length,
        pendingApprovalIds: pending.map((approval) => approval.approvalId),
        pendingApprovalKinds: pending.map((approval) => approval.kind),
        pendingApprovalExecutable: pending.some((approval) => approval.executable),
      };
    } catch {
      return {
        ...task,
        pendingApprovalCount: null,
        pendingApprovalIds: [],
        pendingApprovalKinds: [],
        pendingApprovalExecutable: false,
      };
    }
  }

  function shouldAutoApproverQueue() {
    return hasApproverRole();
  }

  async function loadTasks({
    silent = false,
    approverQueue = null,
    afterCursor = null,
    append = false,
    projectId = null,
  } = {}) {
    if (approverQueue === true) {
      taskListQueueMode = true;
      taskListQueueProjectId =
        typeof projectId === "string" && projectId.trim() ? projectId.trim() : "";
    } else if (approverQueue === false) {
      taskListQueueMode = false;
      taskListQueueProjectId = "";
    }
    const seq = ++taskListLoadSeq;
    try {
      const params = new URLSearchParams();
      if (!taskListQueueMode) {
        params.set("projectId", $("projectId").value.trim() || "P9");
        if (actor()) params.set("creator", actor());
      } else if (taskListQueueProjectId) {
        params.set("projectId", taskListQueueProjectId);
      }
      // Approver queue: no creator/project filters; the coordinator returns own
      // tasks plus maker-checker tasks in the caller's approver projects
      // (non-approvers get own only).
      params.set("limit", "50");
      if (typeof afterCursor === "string" && afterCursor) {
        params.set("afterCursor", afterCursor);
      }
      const page = await api(`/v1/tasks?${params}`);
      if (seq !== taskListLoadSeq) return;
      const items = await Promise.all(
        (page.items || []).map(attachPendingApprovals)
      );
      if (seq !== taskListLoadSeq) return;
      const merged = append ? [...lastTaskListItems, ...items] : items;
      lastTaskListPage = {
        nextCursor:
          typeof page.nextCursor === "string" ? page.nextCursor : "",
        hasMore: page.hasMore === true,
      };
      renderTaskList(merged);
      clearSilentError("tasks");
      if (!silent) {
        log(
          `Loaded ${items.length} task(s)${
            taskListQueueMode ? " from approver queue" : ""
          }.`
        );
      }
    } catch (error) {
      if (seq !== taskListLoadSeq) return;
      if (silent) {
        logOnce("tasks", `Task list refresh failed: ${error.message}`);
      } else {
        log(`Load tasks failed: ${error.message}`);
      }
    }
  }

  function initializeQueue() {
    taskListQueueMode = shouldAutoApproverQueue();
  }

  function refreshTaskListBadges() {
    if (lastTaskListItems.length) renderTaskList(lastTaskListItems);
  }

  function getTaskListItems() {
    return lastTaskListItems;
  }

  function getTaskListPage() {
    return lastTaskListPage;
  }

  return {
    loadTasks, getTaskListItems, loadNodes, initializeQueue, getTaskListPage,
    refreshTaskListBadges,
  };
};
