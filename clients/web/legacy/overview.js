// Own overview refreshes and render the last available project snapshot.
const createLegacyOverview = ({ common, scenarios, issues, navigation, client }) => {
  const {
    $, scenarioBoundText, isPlainObject, makeBadge, phaseBadgeClass, log, logOnce,
    clearSilentError,
  } = common;
  const { scenarioPackForOrigin, scenarioRiskClass } = scenarios;
  const { normalizeIssueOrigin, makeIssueElement, issueOriginTooltip } = issues;
  const { openOverviewQueueItem } = navigation;
  const { api } = client;

  let overviewState = {
    projectId: "",
    data: null,
    loading: false,
    attempted: false,
    loadedAt: 0,
    error: null,
  };
  let overviewRequestSeq = 0;

  function overviewProjectId() {
    return ($("projectId") && $("projectId").value.trim()) || "P9";
  }

  function pageIsHidden() {
    const doc = globalThis.document;
    return Boolean(
      doc && (doc.hidden === true || doc.visibilityState === "hidden")
    );
  }

  function overviewText(value, max = 128, fallback = "—") {
    if (value === null || value === undefined || value === "") return fallback;
    return scenarioBoundText(String(value), max);
  }

  function overviewSeconds(value) {
    if (value === null || value === undefined || value === "") return "n/a";
    const number = Number(value);
    if (!Number.isFinite(number)) return "n/a";
    return `${Math.round(number * 100) / 100}s`;
  }

  function overviewCount(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return "n/a";
    return String(Math.max(0, Math.trunc(number)));
  }

  function overviewMetric(label, value) {
    const row = document.createElement("div");
    row.className = "overview-metric";
    const labelEl = document.createElement("span");
    labelEl.className = "overview-metric-label";
    labelEl.textContent = String(label);
    const valueEl = document.createElement("code");
    valueEl.textContent =
      value === null || value === undefined ? "n/a" : String(value);
    row.append(labelEl, valueEl);
    return row;
  }

  function overviewSetMetrics(containerId, items, emptyText = "") {
    const container = $(containerId);
    if (!container) return;
    container.replaceChildren();
    if (!items.length && emptyText) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = emptyText;
      container.appendChild(empty);
      return;
    }
    for (const [label, value] of items) {
      container.appendChild(overviewMetric(label, value));
    }
  }

  function overviewOrderedKeys(object, known, cap = 32) {
    const source = isPlainObject(object) ? object : {};
    const keys = [];
    for (const key of known) {
      if (Object.prototype.hasOwnProperty.call(source, key)) keys.push(key);
    }
    for (const key of Object.keys(source).sort()) {
      if (!keys.includes(key)) keys.push(key);
    }
    return keys.slice(0, cap);
  }

  function overviewScenarioLabel(id, version) {
    const packId =
      typeof id === "string" && id.trim()
        ? scenarioBoundText(id.trim(), 64)
        : "";
    const packVersion =
      typeof version === "string" && version.trim()
        ? scenarioBoundText(version.trim(), 32)
        : "";
    if (!packId && !packVersion) return "unknown";
    const catalog = packId ? scenarioPackForOrigin(packId) : null;
    const name = catalog ? scenarioBoundText(catalog.name, 64) : "";
    const ref = `${packId || "unknown"}${packVersion ? `@${packVersion}` : ""}`;
    return name ? `${name} (${ref})` : ref;
  }

  function overviewErrorText(error, projectId) {
    const status = error?.status;
    const code = error?.code || "";
    const message = scenarioBoundText(error?.message || "request failed", 300);
    const project = scenarioBoundText(projectId || "?", 128);
    if (code === "UNAUTHENTICATED" || status === 401) {
      return `Overview unavailable (UNAUTHENTICATED): ${message}. Sign in through the configured identity proxy; no metrics are shown until authenticated.`;
    }
    if (code === "FORBIDDEN" || status === 403) {
      return `Overview unavailable for project ${project} (HTTP 403 FORBIDDEN): ${message}. You are not authorized for this project. Ask the operator for a project claim/device binding, or an approver role (<project>:approver or AC_APPROVER_SUBJECTS) if you need to review maker-checker tasks. This dashboard is read-only.`;
    }
    if (code === "NOT_FOUND" || status === 404) {
      return `Overview unavailable (HTTP 404 NOT_FOUND): ${message}. This deployment may be legacy or the web/Caddy allowlist may not expose GET /api/v1/projects/${project}/overview.`;
    }
    if (code === "INVALID_REQUEST" || status === 400) {
      return `Overview rejected (INVALID_REQUEST): ${message}. Check the Project input.`;
    }
    if (code === "MALFORMED") {
      return `Overview response was malformed: ${message}. Nothing was rendered; use Refresh overview to retry.`;
    }
    if (!status) {
      return `Overview could not be loaded: ${message}. Check connectivity and use Refresh overview to retry.`;
    }
    return `Overview failed${code ? ` (${code})` : ""}: ${message}. Use Refresh overview to retry.`;
  }

  function setOverviewNotice(kind, message) {
    const notice = $("overviewNotice");
    if (!notice) return;
    notice.hidden = false;
    notice.className = `alert ${kind}`;
    notice.textContent = message;
  }

  function clearOverviewNotice() {
    const notice = $("overviewNotice");
    if (!notice) return;
    notice.hidden = true;
    notice.className = "alert error";
    notice.textContent = "";
  }

  function normalizeOverviewResponse(raw, requestedProject) {
    if (!isPlainObject(raw)) {
      return { status: "malformed", reason: "response is not a JSON object" };
    }
    if (raw.schemaVersion !== "1") {
      return {
        status: "malformed",
        reason: `unsupported overview schemaVersion ${scenarioBoundText(
          String(raw.schemaVersion ?? "missing"),
          32
        )}`,
      };
    }
    if (
      typeof raw.projectId !== "string" ||
      !raw.projectId ||
      raw.projectId !== requestedProject
    ) {
      return {
        status: "malformed",
        reason: "response projectId does not match the requested project",
      };
    }
    return { status: "ok", data: raw };
  }

  function overviewQueueRow(entry) {
    const approvalId = overviewText(entry.approvalId, 128);
    const taskId = overviewText(entry.taskId, 128);
    const kind = overviewText(entry.kind, 32, "UNKNOWN");
    const phase = overviewText(entry.phase, 64, "UNKNOWN");
    const creator = overviewText(entry.creator, 128, "unknown");
    const goalVersion = overviewText(entry.goalVersion, 32, "?");
    const taskRev = overviewText(entry.taskRev, 32, "?");
    const approvalRev = overviewText(entry.approvalRev, 32, "?");
    const expiresAt = overviewText(entry.expiresAt, 64, "unknown");
    const createdAt = overviewText(entry.createdAt, 64, "unknown");
    const makerChecker = entry.makerCheckerRequired === true;
    const scenarioId =
      typeof entry.scenarioPackId === "string" ? entry.scenarioPackId : "";
    const scenarioVersion =
      typeof entry.scenarioPackVersion === "string"
        ? entry.scenarioPackVersion
        : "";
    const scenarioLabel =
      scenarioId || scenarioVersion
        ? overviewScenarioLabel(scenarioId, scenarioVersion)
        : "";
    const issueOrigin = normalizeIssueOrigin(entry.issueOrigin);
    const rawRequired = Number(entry.requiredApprovals);
    const requiredApprovals =
      Number.isInteger(rawRequired) && rawRequired >= 1 && rawRequired <= 5
        ? rawRequired
        : 1;
    const rawDecisionCount = Number(entry.decisionCount);
    const decisionCount = Number.isFinite(rawDecisionCount)
      ? Math.max(0, Math.trunc(rawDecisionCount))
      : 0;
    const rawRemaining = Number(entry.approvalsRemaining);
    const approvalsRemaining = Number.isFinite(rawRemaining)
      ? Math.max(0, Math.trunc(rawRemaining))
      : Math.max(0, requiredApprovals - decisionCount);
    const partiallyApproved =
      entry.state === "PENDING" && decisionCount > 0;
    const showQuorum = requiredApprovals > 1 || decisionCount > 0;

    const row = document.createElement("div");
    row.className = "node task-row overview-queue-row";
    row.dataset.approvalId = approvalId;
    row.dataset.taskId = taskId;
    row.dataset.kind = kind;
    row.dataset.phase = phase;
    row.dataset.creator = creator;
    row.dataset.makerCheckerRequired = makerChecker ? "true" : "false";
    row.dataset.scenarioPackId = scenarioId;
    row.dataset.scenarioPackVersion = scenarioVersion;
    row.dataset.issueLinked = issueOrigin
      ? issueOrigin.linkable
        ? "true"
        : "false"
      : "";
    row.dataset.issueRepo = issueOrigin ? issueOrigin.repo : "";
    row.dataset.issueNumber = issueOrigin ? issueOrigin.numberText : "";
    row.dataset.requiredApprovals = String(requiredApprovals);
    row.dataset.decisionCount = String(decisionCount);
    row.dataset.approvalsRemaining = String(approvalsRemaining);
    row.dataset.partiallyApproved = partiallyApproved ? "true" : "false";

    const info = document.createElement("div");
    info.className = "node-info";
    const title = document.createElement("strong");
    title.textContent = `${approvalId} · ${kind}`;
    const badges = document.createElement("div");
    badges.className = "row-badges";
    badges.appendChild(makeBadge(`kind ${kind}`, "badge pending"));
    badges.appendChild(makeBadge(`phase ${phase}`, phaseBadgeClass(phase)));
    if (makerChecker) {
      const policyBadge = makeBadge("maker-checker", "badge policy");
      policyBadge.setAttribute(
        "title",
        "Maker-checker approval: another authorized approver must decide; the creator cannot self-approve."
      );
      badges.appendChild(policyBadge);
    }
    if (showQuorum) {
      badges.appendChild(
        makeBadge(
          `approvals ${decisionCount}/${requiredApprovals}`,
          "badge pending"
        )
      );
      if (partiallyApproved) {
        badges.appendChild(makeBadge("partially approved", "badge policy"));
      }
    }
    if (issueOrigin) {
      badges.appendChild(
        makeIssueElement(
          issueOrigin,
          `GitHub issue ${issueOrigin.repo}#${issueOrigin.numberText}`,
          "badge policy issue-badge",
          issueOriginTooltip(issueOrigin)
        )
      );
    }
    if (scenarioLabel) {
      const catalog = scenarioId ? scenarioPackForOrigin(scenarioId) : null;
      badges.appendChild(
        makeBadge(
          `Scenario: ${scenarioLabel}`,
          scenarioRiskClass(catalog ? catalog.riskLevel : "")
        )
      );
    }
    badges.appendChild(
      makeBadge(
        `remaining ${overviewSeconds(entry.remainingSeconds)}`,
        "badge muted"
      )
    );
    badges.appendChild(
      makeBadge(`age ${overviewSeconds(entry.ageSeconds)}`, "badge muted")
    );
    const details = document.createElement("small");
    details.textContent = `task ${taskId} · creator ${creator} · goal v${goalVersion} · task rev ${taskRev} · approval rev ${approvalRev} · expires ${expiresAt} · created ${createdAt}${
      showQuorum
        ? ` · approvals required ${requiredApprovals} · recorded ${decisionCount} · remaining ${approvalsRemaining}`
        : ""
    }`;
    info.append(title, badges, details);

    const actions = document.createElement("div");
    actions.className = "node-actions";
    const review = document.createElement("button");
    review.type = "button";
    review.className = "primary";
    review.textContent = "Review";
    review.setAttribute(
      "title",
      "Load this task and approval for review (read-only; no decision is made)"
    );
    review.addEventListener("click", () => openOverviewQueueItem(entry));
    const open = document.createElement("button");
    open.type = "button";
    open.textContent = "Open";
    open.setAttribute(
      "title",
      "Load this task and approval (read-only; no decision is made)"
    );
    open.addEventListener("click", () => openOverviewQueueItem(entry));
    actions.append(review, open);
    row.append(info, actions);
    return row;
  }

  function renderOverview(data, projectId, { stale = false } = {}) {
    const project = overviewText(projectId, 128);
    const label = $("overviewProjectLabel");
    if (label) {
      label.hidden = false;
      label.textContent = `Project: ${project}`;
      label.dataset.projectId = project;
    }
    const content = $("overviewContent");
    if (content) content.hidden = false;
    const generatedEl = $("overviewGeneratedAt");
    if (generatedEl) {
      generatedEl.textContent = `Generated at: ${overviewText(
        data.generatedAt,
        64
      )} · Project: ${project} · schema v${overviewText(
        data.schemaVersion,
        16
      )} · read-only${
        stale ? " · showing last loaded data (refresh failed)" : ""
      }`;
    }
    const access = isPlainObject(data.access) ? data.access : {};
    const canApprove = access.canApproveMakerChecker === true;
    const scopedRole =
      typeof access.projectScopedRole === "string" &&
      access.projectScopedRole.trim()
        ? scenarioBoundText(access.projectScopedRole.trim(), 128)
        : "";
    const queueSummaryCount = Array.isArray(data.queue) ? data.queue.length : 0;
    const accessEl = $("overviewAccessHint");
    if (accessEl) {
      accessEl.textContent = `Read-only management overview. Approver: ${
        canApprove ? "yes" : "no"
      }${scopedRole ? ` (project-scoped role ${scopedRole})` : ""}. ${
        canApprove
          ? "The actionable queue includes maker-checker approvals from other creators you are authorized to decide (plus your own actionable approvals); the coordinator enforces approver authority."
          : "The actionable queue includes only your own pending approvals; maker-checker approvals from other creators require an approver role (<project>:approver / AC_APPROVER_SUBJECTS)."
      } Project pending approvals: ${overviewCount(
        data.projectPendingApprovals
      )}; actionable rows returned: ${queueSummaryCount}.`;
    }

    const tasks = isPlainObject(data.tasks) ? data.tasks : {};
    const approvals = isPlainObject(data.approvals) ? data.approvals : {};
    const emptyNote = $("overviewEmptyNote");
    if (emptyNote) {
      const isEmpty =
        overviewCount(tasks.total) === "0" &&
        overviewCount(approvals.total) === "0";
      emptyNote.hidden = !isEmpty;
      emptyNote.textContent = isEmpty
        ? `No tasks or approvals recorded for project ${project} yet; metrics show zeros and the queue is empty.`
        : "";
    }

    const taskItems = [
      ["Tasks total", overviewCount(tasks.total)],
      ["Maker-checker tasks", overviewCount(tasks.makerCheckerRequired)],
      ["Issues linked", overviewCount(tasks.issueLinked)],
      ["Tasks last 24h", overviewCount(tasks.last24h)],
      ["Tasks last 7d", overviewCount(tasks.last7d)],
    ];
    const phases = isPlainObject(tasks.byPhase) ? tasks.byPhase : {};
    const knownPhases = [
      "QUEUED",
      "PREPARING",
      "RUNNING",
      "HOLDING",
      "WAITING_DECISION",
      "CORRECTING",
      "VERIFYING",
      "AWAITING_ACCEPTANCE",
      "DONE",
      "BLOCKED",
      "STOPPING",
      "CANCELLED",
      "FAILED",
    ];
    const phaseKeys = [
      ...knownPhases,
      ...Object.keys(phases)
        .filter((key) => !knownPhases.includes(key))
        .sort(),
    ].slice(0, 32);
    for (const key of phaseKeys) {
      taskItems.push([
        `phase ${overviewText(key, 64)}`,
        overviewCount(phases[key] ?? 0),
      ]);
    }
    const usage = Array.isArray(tasks.scenarioUsage)
      ? tasks.scenarioUsage.slice(0, 32)
      : [];
    if (!usage.length) {
      taskItems.push(["Scenario usage", "none"]);
    } else {
      for (const item of usage) {
        if (!isPlainObject(item)) continue;
        taskItems.push([
          `Scenario ${overviewScenarioLabel(
            item.scenarioPackId,
            item.scenarioPackVersion
          )}`,
          overviewCount(item.count),
        ]);
      }
    }
    overviewSetMetrics("overviewTasks", taskItems);

    const approvalItems = [
      ["Approvals total", overviewCount(approvals.total)],
      ["Pending approvals", overviewCount(approvals.pending)],
      ["Pending maker-checker", overviewCount(approvals.pendingMakerChecker)],
      ["Oldest pending age", overviewSeconds(approvals.oldestPendingAgeSeconds)],
      ["Average pending age", overviewSeconds(approvals.avgPendingAgeSeconds)],
    ];
    const byState = isPlainObject(approvals.byState) ? approvals.byState : {};
    for (const key of overviewOrderedKeys(
      byState,
      ["PENDING", "DECIDED", "EXPIRED", "SUPERSEDED"],
      32
    )) {
      approvalItems.push([
        `state ${overviewText(key, 32)}`,
        overviewCount(byState[key]),
      ]);
    }
    const byKind = isPlainObject(approvals.byKind) ? approvals.byKind : {};
    for (const key of overviewOrderedKeys(byKind, ["CORRECTION", "FINAL"], 32)) {
      approvalItems.push([
        `kind ${overviewText(key, 32)}`,
        overviewCount(byKind[key]),
      ]);
    }
    const decisions = isPlainObject(approvals.decisions)
      ? approvals.decisions
      : {};
    approvalItems.push(["Decisions total", overviewCount(decisions.total)]);
    approvalItems.push([
      "Maker-checker decided",
      overviewCount(decisions.makerCheckerDecided),
    ]);
    approvalItems.push([
      "Partially approved",
      overviewCount(approvals.partiallyApproved),
    ]);
    approvalItems.push([
      "Decision records",
      overviewCount(decisions.recorded),
    ]);
    const choices = isPlainObject(decisions.byKindChoice)
      ? decisions.byKindChoice
      : {};
    const knownChoices = [
      "CORRECTION:CORRECT",
      "CORRECTION:REPLAN",
      "CORRECTION:REQUEST_REVISION",
      "CORRECTION:CANCEL",
      "FINAL:ACCEPT",
      "FINAL:RETURN",
    ];
    for (const key of overviewOrderedKeys(choices, knownChoices, 32)) {
      approvalItems.push([
        `choice ${overviewText(key, 64)}`,
        overviewCount(choices[key]),
      ]);
    }
    if (!Object.keys(choices).length) {
      approvalItems.push(["Decisions by choice", "none"]);
    }
    const wait = isPlainObject(approvals.waitSeconds)
      ? approvals.waitSeconds
      : {};
    approvalItems.push(["Wait avg", overviewSeconds(wait.avg)]);
    approvalItems.push(["Wait median", overviewSeconds(wait.median)]);
    approvalItems.push(["Wait samples", overviewCount(wait.sampleCount)]);
    const waitByKind = isPlainObject(wait.byKind) ? wait.byKind : {};
    for (const key of overviewOrderedKeys(
      waitByKind,
      ["CORRECTION", "FINAL"],
      16
    )) {
      const value = isPlainObject(waitByKind[key]) ? waitByKind[key] : {};
      approvalItems.push([
        `Wait ${overviewText(key, 32)} avg`,
        overviewSeconds(value.avg),
      ]);
      approvalItems.push([
        `Wait ${overviewText(key, 32)} median`,
        overviewSeconds(value.median),
      ]);
      approvalItems.push([
        `Wait ${overviewText(key, 32)} samples`,
        overviewCount(value.sampleCount),
      ]);
    }
    overviewSetMetrics("overviewApprovals", approvalItems);

    const rawQueue = Array.isArray(data.queue) ? data.queue : [];
    const queueLimitNumber = Number(data.queueLimit);
    const queueLimit = Number.isFinite(queueLimitNumber)
      ? Math.max(1, Math.min(64, Math.trunc(queueLimitNumber)))
      : 20;
    const renderLimit = Math.min(queueLimit, 20);
    const queue = rawQueue
      .filter((item) => isPlainObject(item))
      .slice(0, renderLimit);
    const truncated = data.queueTruncated === true || rawQueue.length > renderLimit;
    const queueSummary = $("overviewQueueSummary");
    if (queueSummary) {
      queueSummary.textContent = `Project pending approvals: ${overviewCount(
        data.projectPendingApprovals
      )} · actionable rows: ${overviewCount(rawQueue.length)} · rendered: ${
        queue.length
      } · queue limit: ${renderLimit} · truncated: ${
        truncated ? "yes" : "no"
      } · order: oldest first (createdAt ASC, approvalId ASC) — read-only.`;
    }
    const queueContainer = $("overviewQueue");
    if (queueContainer) {
      queueContainer.replaceChildren();
      for (const entry of queue) {
        queueContainer.appendChild(overviewQueueRow(entry));
      }
    }
    const queueEmpty = $("overviewQueueEmpty");
    if (queueEmpty) {
      queueEmpty.hidden = queue.length > 0;
      queueEmpty.textContent =
        queue.length > 0
          ? ""
          : overviewCount(data.projectPendingApprovals) !== "0"
            ? `No actionable pending approvals for your actor in this project (${overviewCount(
                data.projectPendingApprovals
              )} project pending approval(s) exist). Creator-only approvals are visible to their creator; maker-checker approvals are visible to authorized approvers and never to their creator.`
            : "No actionable pending approvals for your actor in this project.";
    }

    const nodes = isPlainObject(data.nodes) ? data.nodes : {};
    const nodeItems = [
      ["Nodes total", overviewCount(nodes.total)],
      ["Nodes online", overviewCount(nodes.online)],
      ["Nodes offline", overviewCount(nodes.offline)],
      ["Nodes truncated", nodes.truncated === true ? "yes" : "no"],
    ];
    const nodeArray = Array.isArray(nodes.items) ? nodes.items.slice(0, 64) : [];
    if (!nodeArray.length) {
      nodeItems.push(["Node directory", "none"]);
    } else {
      for (const node of nodeArray) {
        if (!isPlainObject(node)) continue;
        const nodeId = overviewText(node.nodeId, 128);
        nodeItems.push([
          `node ${nodeId}`,
          `${node.online === true ? "online" : "offline"} · lastSeen ${overviewText(
            node.lastSeen,
            64
          )} · harness ${overviewText(node.harness, 64)}`,
        ]);
      }
    }
    overviewSetMetrics("overviewNodes", nodeItems);

    const controls = isPlainObject(data.controls) ? data.controls : {};
    const commands = isPlainObject(controls.commands) ? controls.commands : {};
    const commandKinds = isPlainObject(commands.byKind) ? commands.byKind : {};
    const commandStatuses = isPlainObject(commands.byStatus)
      ? commands.byStatus
      : {};
    const steer = isPlainObject(controls.steer) ? controls.steer : {};
    const takeovers = isPlainObject(controls.takeovers)
      ? controls.takeovers
      : {};
    const controlItems = [];
    for (const key of overviewOrderedKeys(
      commandKinds,
      [
        "START_RUN",
        "CORRECT",
        "RETURN_FOR_REVISION",
        "REQUEST_STOP",
        "CANCEL_RUN",
        "REQUEST_REPLAN",
        "STEER_RUN",
        "EXPORT_WORKSPACE",
      ],
      32
    )) {
      controlItems.push([
        `command ${overviewText(key, 32)}`,
        overviewCount(commandKinds[key]),
      ]);
    }
    for (const key of overviewOrderedKeys(
      commandStatuses,
      [
        "PENDING",
        "DELIVERED",
        "ACCEPTED",
        "APPLIED",
        "REJECTED",
        "EXPIRED",
        "UNKNOWN",
      ],
      32
    )) {
      controlItems.push([
        `command status ${overviewText(key, 32)}`,
        overviewCount(commandStatuses[key]),
      ]);
    }
    if (!controlItems.length) {
      controlItems.push(["Commands", "none"]);
    }
    controlItems.push(
      ["Steer total", overviewCount(steer.total)],
      ["Steer APPLIED", overviewCount(steer.APPLIED)],
      ["Steer REJECTED", overviewCount(steer.REJECTED)],
      ["Steer UNSUPPORTED", overviewCount(steer.UNSUPPORTED)],
      ["Steer UNKNOWN", overviewCount(steer.UNKNOWN)],
      ["Takeovers total", overviewCount(takeovers.total)],
      ["Takeovers failed", overviewCount(takeovers.failed)],
      ["Takeovers claimed", overviewCount(takeovers.claimed)]
    );
    const takeoverStates = isPlainObject(takeovers.byState)
      ? takeovers.byState
      : {};
    for (const key of overviewOrderedKeys(
      takeoverStates,
      ["EXPORT_PENDING", "READY", "CLAIMED", "FAILED"],
      16
    )) {
      controlItems.push([
        `takeover ${overviewText(key, 32)}`,
        overviewCount(takeoverStates[key]),
      ]);
    }
    controlItems.push(
      ["Exports (EXPORT_WORKSPACE)", overviewCount(controls.exports)],
      ["Handoffs", overviewCount(controls.handoffs)]
    );
    overviewSetMetrics("overviewControls", controlItems);

    const notifications = isPlainObject(data.notifications)
      ? data.notifications
      : {};
    const deliveries = isPlainObject(notifications.deliveriesByStatus)
      ? notifications.deliveriesByStatus
      : {};
    const notificationItems = [
      ["Notifications total", overviewCount(notifications.total)],
    ];
    for (const key of overviewOrderedKeys(
      deliveries,
      ["PENDING", "RETRY", "SENT", "FAILED"],
      16
    )) {
      notificationItems.push([
        `delivery ${overviewText(key, 32)}`,
        overviewCount(deliveries[key]),
      ]);
    }
    overviewSetMetrics("overviewNotifications", notificationItems);

    const evidence = isPlainObject(data.evidence) ? data.evidence : {};
    const audit = isPlainObject(data.audit) ? data.audit : {};
    overviewSetMetrics("overviewEvidence", [
      ["Context manifests", overviewCount(evidence.contextManifests)],
      ["Evidence bundles", overviewCount(evidence.evidenceBundles)],
      ["Handoffs", overviewCount(evidence.handoffs)],
      ["Outbox events", overviewCount(audit.outboxEvents)],
    ]);
  }

  async function loadOverview({
    silent = false,
    initial = false,
    projectId = null,
  } = {}) {
    const target =
      (typeof projectId === "string" && projectId.trim()) || overviewProjectId();
    const seq = ++overviewRequestSeq;
    const previousData = overviewState.data;
    const hadDataForTarget = Boolean(
      previousData && previousData.projectId === target
    );
    overviewState = {
      ...overviewState,
      projectId: target,
      loading: true,
      attempted: true,
    };
    const label = $("overviewProjectLabel");
    if (label) {
      label.hidden = false;
      label.textContent = `Project: ${scenarioBoundText(target, 64)}`;
      label.dataset.projectId = target;
    }
    const statusEl = $("overviewStatus");
    if (!silent || !hadDataForTarget) {
      if (statusEl) {
        statusEl.hidden = false;
        statusEl.textContent = hadDataForTarget
          ? `Refreshing overview for ${scenarioBoundText(target, 64)}…`
          : `Loading overview for ${scenarioBoundText(target, 64)}…`;
      }
    }
    if (!hadDataForTarget) {
      const contentEl = $("overviewContent");
      if (contentEl) contentEl.hidden = true;
    }
    const refreshButton = $("refreshOverviewButton");
    if (refreshButton) refreshButton.disabled = true;
    try {
      const raw = await api(
        `/v1/projects/${encodeURIComponent(target)}/overview`
      );
      if (seq !== overviewRequestSeq) return;
      const normalized = normalizeOverviewResponse(raw, target);
      if (normalized.status !== "ok") {
        const error = {
          code: "MALFORMED",
          message: normalized.reason,
        };
        overviewState = {
          ...overviewState,
          loading: false,
          data: hadDataForTarget ? previousData : null,
          error: normalized.reason,
        };
        if (hadDataForTarget && previousData) {
          renderOverview(previousData, target, { stale: true });
          if (statusEl) {
            statusEl.hidden = false;
            statusEl.textContent = `Showing last loaded overview for ${scenarioBoundText(
              target,
              64
            )} (read-only); refresh failed.`;
          }
        } else {
          const contentEl = $("overviewContent");
          if (contentEl) contentEl.hidden = true;
          if (statusEl) {
            statusEl.hidden = false;
            statusEl.textContent = "Overview unavailable (malformed response).";
          }
        }
        setOverviewNotice("error", overviewErrorText(error, target));
        if (!silent || initial) {
          log(`Load overview failed: malformed response (${normalized.reason}).`);
        } else {
          logOnce("overview", `Overview refresh failed: malformed response.`);
        }
        return;
      }
      overviewState = {
        ...overviewState,
        loading: false,
        data: normalized.data,
        loadedAt: Date.now(),
        error: null,
      };
      renderOverview(normalized.data, target);
      clearOverviewNotice();
      if (statusEl) {
        statusEl.hidden = false;
        statusEl.textContent = `Overview loaded for ${scenarioBoundText(
          target,
          64
        )} (read-only).`;
      }
      if (!silent || initial) {
        log(`Loaded overview for ${scenarioBoundText(target, 64)} (read-only).`);
      } else {
        clearSilentError("overview");
      }
    } catch (error) {
      if (seq !== overviewRequestSeq) return;
      const keepData = Boolean(
        overviewState.data && overviewState.data.projectId === target
      );
      overviewState = {
        ...overviewState,
        loading: false,
        data: keepData ? overviewState.data : null,
        error: error.message || "request failed",
      };
      if (keepData && overviewState.data) {
        renderOverview(overviewState.data, target, { stale: true });
        if (statusEl) {
          statusEl.hidden = false;
          statusEl.textContent = `Showing last loaded overview for ${scenarioBoundText(
            target,
            64
          )} (read-only); refresh failed.`;
        }
      } else {
        const contentEl = $("overviewContent");
        if (contentEl) contentEl.hidden = true;
        if (statusEl) {
          statusEl.hidden = false;
          statusEl.textContent = "Overview unavailable.";
        }
      }
      setOverviewNotice("error", overviewErrorText(error, target));
      if (!silent || initial) {
        log(`Load overview failed: ${error.message}`);
      } else {
        logOnce("overview", `Overview refresh failed: ${error.message}`);
      }
    } finally {
      if (seq === overviewRequestSeq) {
        overviewState = { ...overviewState, loading: false };
        const button = $("refreshOverviewButton");
        if (button) button.disabled = false;
      }
    }
  }

  function getOverviewState() {
    return overviewState;
  }

  return { getOverviewState, pageIsHidden, loadOverview };
};
