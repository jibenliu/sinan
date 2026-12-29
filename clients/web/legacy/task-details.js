// Render task status and approval rows, preserving focus during countdown updates.
const createLegacyTaskDetails = ({ common, issues, scenarios, navigation }) => {
  const {
    $, phaseBadgeClass, sortPendingApprovals, scenarioBoundText,
    taskMakerCheckerRequired, taskRequiredApprovals, makeBadge,
  } = common;
  const { renderIssueOriginDetail } = issues;
  const { scenarioRiskClass } = scenarios;
  const { loadApproval } = navigation;

  let renderedApprovalRows = new Map();

  function renderTaskStatus(task, approvals) {
    const phaseBadgeEl = $("taskPhaseBadge");
    const goalBadgeEl = $("taskGoalVersionBadge");
    const pendingBadgeEl = $("taskPendingBadge");
    const scenarioBadgeEl = $("taskScenarioBadge");
    const makerCheckerBadgeEl = $("taskMakerCheckerBadge");
    const issueOriginEl = $("taskIssueOrigin");
    if (!task) {
      phaseBadgeEl.hidden = true;
      phaseBadgeEl.textContent = "";
      if (goalBadgeEl) {
        goalBadgeEl.hidden = true;
        goalBadgeEl.textContent = "";
      }
      pendingBadgeEl.hidden = true;
      pendingBadgeEl.textContent = "";
      if (scenarioBadgeEl) {
        scenarioBadgeEl.hidden = true;
        scenarioBadgeEl.textContent = "";
      }
      if (makerCheckerBadgeEl) {
        makerCheckerBadgeEl.hidden = true;
        makerCheckerBadgeEl.textContent = "";
        makerCheckerBadgeEl.dataset.makerCheckerRequired = "";
      }
      renderIssueOriginDetail(issueOriginEl, null);
      return;
    }
    const phase = task.phase || "UNKNOWN";
    phaseBadgeEl.hidden = false;
    phaseBadgeEl.className = phaseBadgeClass(phase);
    phaseBadgeEl.textContent = `phase ${phase}`;
    if (goalBadgeEl) {
      goalBadgeEl.hidden = false;
      goalBadgeEl.className = "badge goal";
      goalBadgeEl.textContent = `goal v${task.goalVersion || "?"}`;
    }
    const pending = sortPendingApprovals(approvals);
    const executable = pending.some((approval) => approval.executable);
    pendingBadgeEl.hidden = false;
    if (pending.length) {
      const kinds = [...new Set(pending.map((approval) => approval.kind))].join(
        "/"
      );
      pendingBadgeEl.className = `badge ${executable ? "pending-action" : "pending"}`;
      pendingBadgeEl.textContent = executable
        ? `Action needed: ${pending.length} pending ${kinds}`
        : `${pending.length} pending ${kinds}`;
    } else {
      pendingBadgeEl.className = "badge muted";
      pendingBadgeEl.textContent = "no pending approvals";
    }
    if (scenarioBadgeEl) {
      const scenario =
        task.scenarioPack && typeof task.scenarioPack === "object"
          ? task.scenarioPack
          : null;
      if (scenario && typeof scenario.id === "string" && scenario.id.trim()) {
        const id = scenarioBoundText(scenario.id.trim(), 64);
        const version =
          typeof scenario.version === "string" && scenario.version.trim()
            ? scenarioBoundText(scenario.version.trim(), 32)
            : "";
        const name =
          typeof scenario.name === "string" && scenario.name.trim()
            ? scenarioBoundText(scenario.name.trim(), 64)
            : id;
        const riskLevel =
          typeof scenario.riskLevel === "string"
            ? scenario.riskLevel.trim().toUpperCase()
            : "";
        const label = version ? `${name}@${version}` : name;
        scenarioBadgeEl.hidden = false;
        scenarioBadgeEl.className = `badge ${scenarioRiskClass(riskLevel)}`;
        scenarioBadgeEl.textContent = `Scenario: ${label}`;
        scenarioBadgeEl.dataset.scenarioPackId = id;
        scenarioBadgeEl.dataset.scenarioPackVersion = version;
        scenarioBadgeEl.dataset.riskLevel = riskLevel;
        scenarioBadgeEl.dataset.templateDigest =
          typeof scenario.templateDigest === "string"
            ? scenarioBoundText(scenario.templateDigest, 128)
            : "";
        scenarioBadgeEl.setAttribute(
          "title",
          `Scenario: ${label} (advisory origin; does not grant permission or constrain the goal)`
        );
        scenarioBadgeEl.setAttribute(
          "aria-label",
          `Scenario: ${label} (advisory origin)`
        );
      } else {
        scenarioBadgeEl.hidden = true;
        scenarioBadgeEl.textContent = "";
        scenarioBadgeEl.className = "badge muted";
        scenarioBadgeEl.dataset.scenarioPackId = "";
        scenarioBadgeEl.dataset.scenarioPackVersion = "";
        scenarioBadgeEl.dataset.riskLevel = "";
        scenarioBadgeEl.dataset.templateDigest = "";
      }
    }
    if (makerCheckerBadgeEl) {
      const makerChecker = taskMakerCheckerRequired(task);
      const required = taskRequiredApprovals(task);
      makerCheckerBadgeEl.hidden = !makerChecker;
      makerCheckerBadgeEl.className = "badge policy";
      makerCheckerBadgeEl.textContent = makerChecker
        ? required > 1
          ? `maker-checker ×${required}`
          : "maker-checker required"
        : "";
      makerCheckerBadgeEl.dataset.makerCheckerRequired = makerChecker
        ? "true"
        : "false";
      makerCheckerBadgeEl.dataset.requiredApprovals = String(required);
      if (makerChecker) {
        makerCheckerBadgeEl.setAttribute(
          "title",
          required > 1
            ? `Maker-checker quorum: ${required} distinct authorized approvers must approve; the task creator cannot self-approve.`
            : "Maker-checker approval policy: a different authorized approver must decide; the task creator cannot self-approve."
        );
        makerCheckerBadgeEl.setAttribute(
          "aria-label",
          required > 1
            ? `Maker-checker required: ${required} approvals required`
            : "Maker-checker required: another approver must decide"
        );
      } else {
        makerCheckerBadgeEl.setAttribute("title", "");
        makerCheckerBadgeEl.setAttribute("aria-label", "");
      }
    }
    renderIssueOriginDetail(issueOriginEl, task.issueOrigin);
  }

  function renderApprovalAlert(approvals) {
    const alert = $("approvalAlert");
    if (!alert) return;
    const pending = sortPendingApprovals(approvals);
    const signature = JSON.stringify(
      pending.map((approval) => [
        approval.approvalId,
        approval.kind,
        approval.executable === true,
      ])
    );
    if (
      alert.dataset.renderSignature === signature &&
      alert.dataset.approvalAlertRendered === "true"
    ) {
      return;
    }
    alert.dataset.renderSignature = signature;
    alert.dataset.approvalAlertRendered = "true";
    alert.replaceChildren();
    if (!pending.length) {
      alert.hidden = true;
      alert.className = "alert pending";
      return;
    }
    const executable = pending.filter((approval) => approval.executable);
    alert.hidden = false;
    alert.className = `alert ${executable.length ? "pending" : "warning"}`;
    const message = document.createElement("strong");
    if (executable.length) {
      message.textContent =
        executable.length === 1
          ? `Action needed: pending ${executable[0].kind} approval ${executable[0].approvalId}.`
          : `Action needed: ${executable.length} pending approvals.`;
    } else {
      message.textContent = `Pending ${pending[0].kind} approval ${pending[0].approvalId} is not executable right now.`;
    }
    const hint = document.createElement("span");
    hint.textContent =
      "Auto refresh keeps this approval current; choose a decision below to continue.";
    alert.append(message, hint);
    for (const approval of pending) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = approval.executable ? "primary" : "";
      button.textContent = `Open ${approval.kind}`;
      button.addEventListener("click", () => {
        $("approvalId").value = approval.approvalId;
        loadApproval();
      });
      alert.appendChild(button);
    }
  }

  const APPROVAL_COUNTDOWN_ATTR = "data-approval-countdown";

  function approvalCountdownDeadline(approval) {
    const remaining = Number(approval && approval.remainingSeconds);
    if (Number.isFinite(remaining) && remaining >= 0) {
      return Date.now() + remaining * 1000;
    }
    const expires = Date.parse(String((approval && approval.expiresAt) || ""));
    return Number.isFinite(expires) ? expires : 0;
  }

  function approvalCalloutText(approval, remainingSeconds) {
    const remaining = Math.max(0, Math.ceil(Number(remainingSeconds) || 0));
    return approval.executable
      ? `Action needed: ${approval.kind} approval ${approval.approvalId} is waiting for a decision (${remaining}s remaining).`
      : `Pending ${approval.kind} approval ${approval.approvalId} is not executable right now.`;
  }

  function approvalRowText(approval, remainingSeconds) {
    const remaining = Math.max(0, Math.trunc(Number(remainingSeconds) || 0));
    const base = `${approval.state} · taskRev ${approval.taskRev} · approvalRev ${approval.approvalRev}`;
    return approval.state === "PENDING" ? `${base} · ${remaining}s left` : base;
  }

  function updateRenderedApprovalRows(approvals) {
    for (const approval of Array.isArray(approvals) ? approvals : []) {
      const row = renderedApprovalRows.get(approval && approval.approvalId);
      if (row) row.textContent = approvalRowText(approval, approval.remainingSeconds);
    }
  }

  function updateLegacyCountdowns() {
    try {
      const now = Date.now();
      for (const node of document.querySelectorAll(`[${APPROVAL_COUNTDOWN_ATTR}]`)) {
        const deadline = Number(node.dataset.deadline || 0);
        const remaining = deadline ? Math.max(0, Math.ceil((deadline - now) / 1000)) : 0;
        const kind = node.dataset.approvalCountdown;
        if (kind === "callout") {
          node.textContent = approvalCalloutText(
            {
              kind: node.dataset.kind || "APPROVAL",
              approvalId: node.dataset.approvalId || "",
              executable: node.dataset.executable === "true",
            },
            remaining
          );
        } else if (kind === "row") {
          node.textContent = `${node.dataset.state || ""} · taskRev ${
            node.dataset.taskRev || "?"
          } · approvalRev ${node.dataset.approvalRev || "?"} · ${remaining}s left`;
        } else if (kind === "summary") {
          node.textContent = String(remaining);
        }
      }
    } catch {
      // DOM countdown updates are best-effort.
    }
  }

  function refreshLegacyCountdownDeadlines(approvals) {
    try {
      const list = Array.isArray(approvals) ? approvals : [];
      const deadlines = new Map(
        list
          .filter((approval) => approval && approval.approvalId)
          .map((approval) => [approval.approvalId, approvalCountdownDeadline(approval)])
      );
      for (const node of document.querySelectorAll(`[${APPROVAL_COUNTDOWN_ATTR}]`)) {
        const id = node.dataset.approvalId || "";
        if (deadlines.has(id)) node.dataset.deadline = String(deadlines.get(id));
      }
      updateLegacyCountdowns();
    } catch {
      // Best-effort.
    }
  }

  function approvalRowsSignature(approvals) {
    return JSON.stringify(
      (Array.isArray(approvals) ? approvals : []).map((approval) => {
        const copy = { ...approval };
        delete copy.remainingSeconds;
        delete copy.expiresAt;
        return copy;
      })
    );
  }

  function taskRenderSignature(task) {
    if (!task) return "";
    const copy = { ...task };
    delete copy.approvals;
    delete copy.generatedAt;
    return JSON.stringify({
      task: copy,
      approvals: approvalRowsSignature(task.approvals || []),
    });
  }

  function renderTaskApprovals(approvals) {
    const container = $("taskApprovals");
    if (!container) return;
    const list = Array.isArray(approvals) ? approvals : [];
    const signature = approvalRowsSignature(list);
    if (
      container.dataset.renderSignature === signature &&
      container.dataset.approvalsRendered === "true"
    ) {
      updateRenderedApprovalRows(list);
      refreshLegacyCountdownDeadlines(list);
      return;
    }
    container.dataset.renderSignature = signature;
    container.dataset.approvalsRendered = "true";
    renderedApprovalRows = new Map();
    container.replaceChildren();
    if (!list.length) {
      const empty = document.createElement("p");
      empty.className = "hint";
      empty.textContent = "No approvals for this task.";
      container.appendChild(empty);
      return;
    }
    for (const approval of list) {
      const pending = approval.state === "PENDING";
      const row = document.createElement("div");
      row.className = `node approval-row${pending ? " pending" : ""}`;
      row.dataset.approvalId = approval.approvalId;
      row.dataset.state = approval.state;
      const info = document.createElement("div");
      info.className = "node-info";
      const title = document.createElement("strong");
      title.textContent = `${approval.approvalId} · ${approval.kind}`;
      const badges = document.createElement("div");
      badges.className = "row-badges";
      if (pending) {
        badges.appendChild(
          makeBadge(
            approval.executable
              ? "PENDING · action needed"
              : "PENDING · not executable",
            approval.executable ? "badge pending-action" : "badge pending"
          )
        );
      } else {
        badges.appendChild(makeBadge(approval.state, "badge muted"));
      }
      const details = document.createElement("small");
      const baseText = `${approval.state} · taskRev ${approval.taskRev} · approvalRev ${approval.approvalRev}`;
      if (pending) {
        details.dataset.approvalCountdown = "row";
        details.dataset.approvalId = approval.approvalId;
        details.dataset.deadline = String(approvalCountdownDeadline(approval));
        details.dataset.state = approval.state || "";
        details.dataset.taskRev = approval.taskRev || "";
        details.dataset.approvalRev = approval.approvalRev || "";
        details.textContent = approvalRowText(approval, approval.remainingSeconds);
      } else {
        details.textContent = baseText;
      }
      if (pending) renderedApprovalRows.set(approval.approvalId, details);
      info.append(title, badges, details);
      const open = document.createElement("button");
      open.type = "button";
      open.textContent = pending ? "Review" : "Open";
      if (pending) open.className = "primary";
      open.addEventListener("click", () => {
        $("approvalId").value = approval.approvalId;
        loadApproval();
      });
      row.append(info, open);
      container.appendChild(row);
    }
  }

  return {
    approvalCalloutText, refreshLegacyCountdownDeadlines, approvalCountdownDeadline,
    taskRenderSignature, renderTaskStatus, renderApprovalAlert, renderTaskApprovals,
    updateLegacyCountdowns,
  };
};
