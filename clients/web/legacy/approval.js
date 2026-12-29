// Render approval details and decision eligibility. Decisions are submitted by the operation controller.
const createLegacyApproval = ({
  taskDetails, client, navigation, tasks, common, preview, issues, decideApproval,
}) => {
  const {
    approvalCalloutText, refreshLegacyCountdownDeadlines, approvalCountdownDeadline,
  } = taskDetails;
  const { actor, getWebIdentity } = client;
  const { getCurrentTask, getCurrentApproval } = navigation;
  const { getTaskListItems } = tasks;
  const { isPlainObject, taskMakerCheckerRequired, $, scenarioBoundText, summaryItem } = common;
  const { renderApprovalPreview } = preview;
  const { issueOriginSourceElement } = issues;

  const MAKER_CHECKER_REQUIRED_TEXT =
    "Maker-checker required: another approver must decide; creator cannot self-approve.";
  const APPROVER_NOT_AUTHORIZED_TEXT =
    "You are not an authorized approver for this task's project.";
  const ALREADY_DECIDED_TEXT =
    "You already recorded a decision for this approval; waiting for additional approvers.";
  let renderedApprovalCallout = null;

  // Countdown nodes are tracked by reference so in-place updates work both in a
  // real browser and in the lightweight DOM stub used by client_behavior.
  function updateRenderedApprovalCountdown(approval) {
    if (!approval || !renderedApprovalCallout) return;
    renderedApprovalCallout.textContent = approvalCalloutText(
      approval,
      approval.remainingSeconds
    );
  }

  function approvalCardSignature(approval) {
    if (!approval) return "";
    const copy = { ...approval };
    delete copy.remainingSeconds;
    delete copy.expiresAt;
    let creator = "";
    let selfApproval = false;
    let contractBound = false;
    try {
      const governance = approvalGovernance(approval);
      creator = (governance.task && governance.task.creator) || "";
      selfApproval = governance.selfApproval === true;
      contractBound = governance.contractBound;
    } catch {
      // Keep the signature conservative if governance cannot be derived.
    }
    return JSON.stringify({ approval: copy, actor: actor(), creator, selfApproval, contractBound });
  }

  function approvalTaskContext(approval) {
    if (!approval || typeof approval !== "object") return null;
    if (
      getCurrentTask() &&
      typeof getCurrentTask() === "object" &&
      (!approval.taskId || getCurrentTask().taskId === approval.taskId)
    ) {
      return getCurrentTask();
    }
    // Fallback to the loaded task-list row (which carries creator and
    // makerCheckerRequired from Q1) when an approval is opened directly by id.
    if (approval.taskId && Array.isArray(getTaskListItems())) {
      const listed = getTaskListItems().find(
        (item) => item && item.taskId === approval.taskId
      );
      if (listed) return listed;
    }
    return null;
  }

  function approvalQuorum(approval) {
    const rawRequired = Number(approval && approval.requiredApprovals);
    const required =
      Number.isInteger(rawRequired) && rawRequired >= 1 && rawRequired <= 5
        ? rawRequired
        : 1;
    const decisions = Array.isArray(approval && approval.decisions)
      ? approval.decisions.filter(
          (item) =>
            isPlainObject(item) &&
            typeof item.actor === "string" &&
            item.actor.trim()
        )
      : [];
    // Legacy DECIDED approvals may predate decision rows; synthesize one from the
    // final actor/choice so progress and the decisions list stay meaningful.
    if (
      !decisions.length &&
      approval &&
      approval.state === "DECIDED" &&
      typeof approval.actor === "string" &&
      approval.actor.trim()
    ) {
      decisions.push({
        decisionId: "",
        actor: approval.actor,
        choice: approval.choice || "?",
        decidedAt: approval.decidedAt || approval.updatedAt || "",
      });
    }
    const rawCount = Number(
      approval && approval.decisionCount !== undefined
        ? approval.decisionCount
        : decisions.length
    );
    let count = Number.isFinite(rawCount) ? Math.max(0, Math.trunc(rawCount)) : 0;
    if (decisions.length > count) count = decisions.length;
    if (count > required) count = required;
    const rawRemaining = Number(approval && approval.approvalsRemaining);
    const state = approval && approval.state;
    const remaining = Number.isFinite(rawRemaining)
      ? Math.max(0, Math.trunc(rawRemaining))
      : state === "PENDING"
        ? Math.max(0, required - count)
        : 0;
    return { required, count, remaining, decisions };
  }

  function approvalGovernance(approval) {
    const task = approvalTaskContext(approval);
    const makerChecker = task ? taskMakerCheckerRequired(task) : false;
    const creator =
      task && typeof task.creator === "string" ? task.creator.trim() : "";
    const currentActor = (actor() || "").trim();
    const selfApproval =
      makerChecker && Boolean(creator) && currentActor === creator;
    const quorum = approvalQuorum(approval);
    const actorAlreadyDecided =
      Boolean(approval) &&
      approval.state === "PENDING" &&
      Boolean(currentActor) &&
      quorum.decisions.some(
        (decision) => decision.actor.trim() === currentActor
      );
    return {
      task,
      contractBound: Boolean(
        (task?.acceptanceMode && task.acceptanceMode !== "LEGACY") ||
        approval?.boundFacts?.attemptId || approval?.boundFacts?.contractDigest
      ),
      makerChecker,
      creator,
      currentActor,
      selfApproval,
      quorum,
      actorAlreadyDecided,
    };
  }

  function clearApprovalDecisionError() {
    const alertEl = $("approvalDecisionAlert");
    if (!alertEl) return;
    alertEl.hidden = true;
    alertEl.className = "alert error";
    alertEl.textContent = "";
    alertEl.dataset.code = "";
  }

  function setApprovalDecisionError(message, code = "") {
    const alertEl = $("approvalDecisionAlert");
    if (!alertEl) return;
    alertEl.hidden = false;
    alertEl.className = "alert error";
    alertEl.textContent = message;
    alertEl.dataset.code = code || "";
  }

  function clearApprovalDecisionNotice() {
    const notice = $("approvalDecisionNotice");
    if (!notice) return;
    notice.hidden = true;
    notice.className = "alert success";
    notice.textContent = "";
  }

  function setApprovalDecisionNotice(message) {
    const notice = $("approvalDecisionNotice");
    if (!notice) return;
    notice.hidden = false;
    notice.className = "alert success";
    notice.textContent = message;
  }

  function approvalDecisionErrorMessage(error) {
    const code = error?.code || "";
    const status = error?.status;
    const message = error?.message || "request failed";
    if (
      code === "SELF_APPROVAL_FORBIDDEN" ||
      (status === 403 &&
        /self-approv|creator cannot decide|another approver/i.test(message))
    ) {
      return { text: MAKER_CHECKER_REQUIRED_TEXT, code: code || "SELF_APPROVAL_FORBIDDEN", refresh: true };
    }
    if (code === "APPROVER_NOT_AUTHORIZED") {
      return {
        text: APPROVER_NOT_AUTHORIZED_TEXT,
        code,
        refresh: true,
      };
    }
    if (code === "FORBIDDEN" || status === 403) {
      return {
        text: `Decision forbidden (FORBIDDEN): ${message}`,
        code: code || "FORBIDDEN",
        refresh: true,
      };
    }
    if (
      code === "APPROVAL_ALREADY_DECIDED" ||
      (status === 409 && /already recorded a decision/i.test(message))
    ) {
      return {
        text: ALREADY_DECIDED_TEXT,
        code: code || "APPROVAL_ALREADY_DECIDED",
        refresh: true,
      };
    }
    if (
      status === 409 ||
      code === "REV_CONFLICT" ||
      code === "APPROVAL_STALE" ||
      code === "BOUND_DIGEST_MISMATCH" ||
      code === "APPROVAL_FINAL" ||
      code === "EXPIRED" ||
      /CONFLICT|STALE/.test(code)
    ) {
      return {
        text: `Decision conflict (${code || "CONFLICT"}): ${message}. The task and approvals were refreshed; review and retry.`,
        code: code || "CONFLICT",
        refresh: true,
      };
    }
    if (status === 404 || code === "NOT_FOUND") {
      return {
        text: `Approval not found (NOT_FOUND): ${message}. The task and approvals were refreshed.`,
        code: code || "NOT_FOUND",
        refresh: true,
      };
    }
    if (code === "INVALID_REQUEST" || status === 400) {
      return {
        text: `Decision rejected (INVALID_REQUEST): ${message}`,
        code: code || "INVALID_REQUEST",
        refresh: false,
      };
    }
    if (code === "UNAUTHENTICATED" || status === 401) {
      return {
        text: `Not authenticated (UNAUTHENTICATED): ${message}`,
        code: code || "UNAUTHENTICATED",
        refresh: false,
      };
    }
    return {
      text: `Decision failed: ${message}`,
      code: code || "",
      refresh: false,
    };
  }

  function renderApproval(approval) {
    const card = $("approvalCard");
    if (!card) return;
    const signature = approvalCardSignature(approval);
    if (
      approval &&
      card.dataset.approvalCardRendered === "true" &&
      card.dataset.renderSignature === signature &&
      card.dataset.approvalId === approval.approvalId
    ) {
      // Unchanged approval (only the countdown moved): keep the rendered card and
      // any focused decision button, and tick countdown text in place.
      updateRenderedApprovalCountdown(approval);
      refreshLegacyCountdownDeadlines([approval]);
      return;
    }
    card.dataset.renderSignature = approval ? signature : "";
    card.dataset.approvalId = approval ? approval.approvalId || "" : "";
    card.dataset.approvalCardRendered = "true";
    card.replaceChildren();
    renderedApprovalCallout = null;
    if (!approval) {
      card.className = "approval";
      card.textContent = "No approval loaded.";
      renderApprovalPreview(null);
      return;
    }
    const pending = approval.state === "PENDING";
    const governance = approvalGovernance(approval);
    const selfBlocked = governance.selfApproval;
    card.className = `approval${pending ? " pending" : ""}`;
    if (pending) {
      const callout = document.createElement("p");
      callout.className = `callout ${approval.executable ? "pending" : "warning"}`;
      callout.dataset.approvalCountdown = "callout";
      callout.dataset.approvalId = approval.approvalId || "";
      callout.dataset.kind = approval.kind || "APPROVAL";
      callout.dataset.executable = approval.executable ? "true" : "false";
      callout.dataset.deadline = String(approvalCountdownDeadline(approval));
      callout.textContent = approvalCalloutText(
        approval,
        approval.remainingSeconds
      );
      renderedApprovalCallout = callout;
      card.appendChild(callout);
    }
    const issueSource = issueOriginSourceElement(governance.task);
    if (issueSource) card.appendChild(issueSource);
    if (governance.makerChecker) {
      const note = document.createElement("div");
      note.className = "callout warning maker-checker-note";
      note.setAttribute("role", "status");
      note.dataset.makerChecker = "true";
      note.dataset.selfApprovalBlocked = selfBlocked ? "true" : "false";
      note.dataset.creator = governance.creator;
      note.dataset.currentActor = governance.currentActor;
      note.setAttribute(
        "title",
        `Task creator: ${governance.creator || "unknown"}; current actor: ${
          governance.currentActor || "(unknown)"
        }. Another authorized approver must decide.`
      );
      if (selfBlocked) {
        note.textContent = MAKER_CHECKER_REQUIRED_TEXT;
      } else {
        note.textContent = `Maker-checker required: another approver must decide. Current actor: ${
          governance.currentActor || "(unknown)"
        }; task creator: ${
          governance.creator || "unknown"
        }. You are not the creator, so decisions are enabled; approver authorization is enforced by the coordinator (approver or project approver role, or configured approver allowlist).`;
      }
      card.appendChild(note);
      if (selfBlocked) {
        const detail = document.createElement("p");
        detail.className = "hint maker-checker-detail";
        detail.textContent = `Task creator: ${governance.creator}; current actor: ${governance.currentActor}. Only a different authorized approver may decide; refresh and audit remain available and this card stays read-only.`;
        card.appendChild(detail);
      }
    }
    const quorum = governance.quorum;
    const quorumEl = document.createElement("div");
    quorumEl.className = "callout neutral quorum-progress";
    quorumEl.setAttribute("role", "status");
    quorumEl.dataset.requiredApprovals = String(quorum.required);
    quorumEl.dataset.decisionCount = String(quorum.count);
    quorumEl.dataset.approvalsRemaining = String(quorum.remaining);
    quorumEl.dataset.approvalState = approval.state || "";
    quorumEl.dataset.alreadyDecided = governance.actorAlreadyDecided
      ? "true"
      : "false";
    quorumEl.textContent = `${quorum.required} approval${
      quorum.required === 1 ? "" : "s"
    } required · ${quorum.count} recorded · ${quorum.remaining} remaining${
      approval.state === "PENDING" && quorum.remaining > 0
        ? " · waiting for additional approvers"
        : approval.state === "DECIDED"
          ? " · quorum finalized"
          : ""
    }`;
    card.appendChild(quorumEl);
    if (governance.actorAlreadyDecided) {
      const already = document.createElement("div");
      already.className = "callout warning quorum-already-decided";
      already.setAttribute("role", "status");
      already.textContent = ALREADY_DECIDED_TEXT;
      card.appendChild(already);
    }
    const decisionsBox = document.createElement("div");
    decisionsBox.className = "quorum-decisions";
    decisionsBox.setAttribute("role", "status");
    const decisionsTitle = document.createElement("p");
    decisionsTitle.className = "quorum-decisions-title";
    decisionsTitle.textContent = `Decisions recorded (${quorum.count} of ${quorum.required} required)`;
    decisionsBox.appendChild(decisionsTitle);
    if (!quorum.decisions.length) {
      const none = document.createElement("p");
      none.className = "hint";
      none.textContent = "No decisions recorded yet.";
      decisionsBox.appendChild(none);
    } else {
      for (const decision of quorum.decisions.slice(0, 10)) {
        const actorText = scenarioBoundText(decision.actor.trim(), 128);
        const choiceText = scenarioBoundText(decision.choice || "?", 32);
        const decidedAtText = scenarioBoundText(
          decision.decidedAt || "unknown",
          64
        );
        const row = document.createElement("div");
        row.className = "quorum-decision-row";
        row.dataset.actor = actorText;
        row.dataset.choice = choiceText;
        row.dataset.decidedAt = decidedAtText;
        row.textContent = `${actorText} · ${choiceText} · ${decidedAtText}`;
        decisionsBox.appendChild(row);
      }
      if (quorum.decisions.length > 10) {
        const more = document.createElement("p");
        more.className = "hint";
        more.textContent = `… and ${
          quorum.decisions.length - 10
        } more decision(s) not shown.`;
        decisionsBox.appendChild(more);
      }
    }
    card.appendChild(decisionsBox);
    const summary = document.createElement("div");
    summary.className = "summary";
    const summaryItems = [
      summaryItem("approvalId", approval.approvalId),
      summaryItem("kind", approval.kind),
      summaryItem("state", approval.state),
      summaryItem("approvalRev", approval.approvalRev),
      summaryItem("taskRev", approval.taskRev),
      summaryItem("remainingSeconds", approval.remainingSeconds),
      summaryItem("executable", approval.executable),
      summaryItem("boundDigest", approval.boundDigest)
    ];
    if (approval.requiredApprovals !== undefined) {
      summaryItems.push(
        summaryItem("requiredApprovals", approval.requiredApprovals)
      );
    }
    if (approval.decisionCount !== undefined) {
      summaryItems.push(summaryItem("decisionCount", approval.decisionCount));
    }
    if (approval.approvalsRemaining !== undefined) {
      summaryItems.push(
        summaryItem("approvalsRemaining", approval.approvalsRemaining)
      );
    }
    summary.append(...summaryItems);
    card.appendChild(summary);
    const choices = document.createElement("div");
    choices.className = "choices";
    const actorAlreadyDecided = governance.actorAlreadyDecided;
    if (governance.contractBound) {
      const link = document.createElement("a");
      const params = new URLSearchParams({
        task: approval.taskId, approval: approval.approvalId, tab: "approvals",
      });
      if (governance.task?.projectId) params.set("project", governance.task.projectId);
      link.href = "?" + params.toString();
      link.textContent = "Review the acceptance report and decide in the task workspace.";
      choices.appendChild(link);
    }
    for (const choice of governance.contractBound ? [] : approval.choices || []) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = choice;
      if (choice === "CANCEL" || choice === "RETURN") {
        button.className = "danger";
      }
      button.disabled =
        approval.state !== "PENDING" ||
        !approval.executable ||
        selfBlocked ||
        actorAlreadyDecided;
      if (selfBlocked) {
        button.dataset.selfApprovalBlocked = "true";
        button.setAttribute(
          "title",
          "Maker-checker required: another approver must decide; creator cannot self-approve."
        );
        button.setAttribute(
          "aria-label",
          `${choice} disabled: maker-checker requires a different approver`
        );
      } else if (actorAlreadyDecided) {
        button.dataset.alreadyDecided = "true";
        button.setAttribute("title", ALREADY_DECIDED_TEXT);
        button.setAttribute(
          "aria-label",
          `${choice} disabled: ${ALREADY_DECIDED_TEXT}`
        );
      }
      button.addEventListener("click", () => decideApproval(choice));
      choices.appendChild(button);
    }
    card.appendChild(choices);
    renderApprovalPreview(approval);
  }

  function onActorChanged() {
    if (getWebIdentity().mode === "trusted-header") return;
    clearApprovalDecisionError();
    clearApprovalDecisionNotice();
    if (getCurrentApproval()) renderApproval(getCurrentApproval());
  }

  return {
    clearApprovalDecisionError, clearApprovalDecisionNotice, renderApproval,
    approvalGovernance, setApprovalDecisionError, MAKER_CHECKER_REQUIRED_TEXT,
    ALREADY_DECIDED_TEXT, setApprovalDecisionNotice, approvalDecisionErrorMessage,
    onActorChanged,
  };
};
