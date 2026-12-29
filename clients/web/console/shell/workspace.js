import { approvalDefaultHeading } from "../core/defaultview.js";
import { el } from "../core/dom.js";
import { cleanText, boundedCount, issueOriginOf, timeLabel } from "../core/format.js";
import { singleLine as wbSingleLine } from "../core/workbench.js";
import { wbHumanDeadlineText } from "../panels/common.js";
import {
  makeBadge, phaseBadge, approvalStateLabel, countdownDeadlineAttr, appendClean,
  issueElement,
} from "./dom.js";
import { t } from "./language.js";

function workspaceBadge(text, tone = "idle", extra = {}) {
  return makeBadge(text, tone, "", extra);
}

export function createWorkspaceHeader({ readWorkspace, resolveRowTitle, scenarioLabelFor, readTaskList }) {
  function renderCreateWorkspaceDetails(container) {
    const state = readWorkspace();
    const title = el("h1", {
      className: "ac-workspace-title",
      id: "consoleWorkspaceTitle",
      attrs: { tabindex: "-1" },
      text: t("newTask"),
    });
    const badges = el("div", {
      className: "ac-workspace-badges",
      id: "consoleWorkspaceBadges",
    }, [
      workspaceBadge(t("newTask"), "idle"),
      workspaceBadge(
        `${t("projectLabel")}: ${cleanText(state.project, 64)}`,
        "idle"
      ),
    ]);
    const meta = el("div", { className: "ac-workspace-meta", id: "consoleWorkspaceMeta" }, [
      el("span", { text: `${t("actorLabel")}: ${cleanText(state.actor || "—", 64)}` }),
    ]);
    const note = el("p", {
      className: "ac-workspace-note",
      id: "consoleWorkspaceNote",
      text: `${t("newTaskLegacyNote")} ${t("workspaceCreateNote")}`,
    });
    container.replaceChildren(title, badges, meta, note);
  }

  function renderWorkspaceError(container, { task, taskId, approvalId, error, errorCode, invalid }) {
    const mismatch = errorCode === "APPROVAL_TASK_MISMATCH";
    const errorText = invalid
      ? t("workspaceInvalidDeepLink")
      : mismatch
        ? t("workspaceApprovalMismatch")
        : error || t("workspaceLoadErrorBody");
    const title = el("h1", {
      className: "ac-workspace-title",
      id: "consoleWorkspaceTitle",
      attrs: { tabindex: "-1" },
      text: task
        ? resolveRowTitle(task).title || taskId || t("workspaceLoadErrorTitle")
        : t("workspaceLoadErrorTitle"),
    });
    const badges = el("div", {
      className: "ac-workspace-badges",
      id: "consoleWorkspaceBadges",
    });
    if (task) badges.append(phaseBadge(task.phase));
    else if (taskId) badges.append(workspaceBadge(cleanText(taskId, 64), "idle"));
    if (approvalId) {
      badges.append(
        workspaceBadge(
          `${t("workspaceApprovalLabel")} ${cleanText(approvalId, 64)}`,
          "warning"
        )
      );
    }
    const actions = [
      invalid
        ? null
        : el("button", {
            className: "ac-button ac-primary",
            id: "consoleWorkspaceRetry",
            attrs: { type: "button", "data-action": "retry-workspace" },
            text: t("workspaceRetry"),
          }),
      el("button", {
        className: "ac-button ac-subtle",
        attrs: { type: "button", "data-action": "back" },
        text: t("backToTasks"),
      }),
    ].filter(Boolean);
    const box = el(
      "div",
      {
        className: "ac-workspace-error",
        id: "consoleWorkspaceError",
        attrs: {
          role: "alert",
          tabindex: "-1",
          "data-workspace-error": invalid ? "INVALID_DEEP_LINK" : errorCode || "LOAD_FAILED",
        },
      },
      [
        el("strong", { text: t("workspaceLoadErrorTitle") }),
        el("p", { text: errorText }),
        invalid || mismatch
          ? null
          : el("p", { className: "ac-hint", text: t("workspaceLoadErrorBody") }),
        el("div", { className: "ac-wizard-row-start" }, actions),
      ].filter(Boolean)
    );
    const note = el("p", {
      className: "ac-workspace-note",
      id: "consoleWorkspaceNote",
      text: t("workspaceLoadErrorBody"),
    });
    container.replaceChildren(title, badges, box, note);
  }

  function renderTaskWorkspaceDetails(container) {
    const state = readWorkspace();
    const task = state.currentTask;
    const approval = state.currentApproval;
    const taskId =
      (state.workspace && state.workspace.taskId) ||
      (task && task.taskId) ||
      "";
    const approvalId =
      (state.workspace && state.workspace.approvalId) ||
      (approval && approval.approvalId) ||
      "";
    const loading = Boolean(state.workspace && state.workspace.loading);
    const workspaceError = state.workspace && state.workspace.error;
    const deepLink = Boolean(state.workspace && state.workspace.deepLink);
    if (workspaceError) {
      renderWorkspaceError(container, {
        task,
        taskId,
        approvalId,
        error: String(workspaceError),
        errorCode: state.workspace.errorCode || "",
        invalid: state.workspace.invalid === true,
      });
      return;
    }
    if (!task) {
      const title = el("h1", {
        className: "ac-workspace-title",
        id: "consoleWorkspaceTitle",
        attrs: { tabindex: "-1" },
        text: loading
          ? t("workspaceLoading")
          : taskId
            ? t("noTitleFallback", { id: cleanText(taskId, 80) })
            : t("workspaceNoTask"),
      });
      const titleRow = el("div", { className: "ac-workspace-title-row" }, [title]);
      const badges = el("div", { className: "ac-workspace-badges", id: "consoleWorkspaceBadges" });
      titleRow.append(badges);
      if (taskId) badges.append(workspaceBadge(cleanText(taskId, 64), "idle"));
      const noteText = loading ? t("workspaceLoading") : "";
      const note = el("p", {
        className: "ac-workspace-note",
        id: "consoleWorkspaceNote",
        attrs: { "data-deep-link": deepLink ? "true" : "false", hidden: !noteText },
        text: noteText,
      });
      container.replaceChildren(titleRow, note);
      return;
    }

    /* Stage 6A header compaction: the header is the single source of task
     * identity + phase + approval summary. Overview does not repeat the title,
     * phase, goal, run or creator; it starts with the derived summary cards. */
    const titleInfo = resolveRowTitle(task);
    // Stage 8 Gate P2: header shows the human scenario name (not the raw task
    // title/instruction ref). Raw title/instruction ref live in Technical details.
    const scenarioNameForHeader = scenarioLabelFor(task).replace(/@[^@]*$/, "").trim();
    let pendingKindForHeader = "";
    for (const item of Array.isArray(task.approvals) ? task.approvals : []) {
      if (item && item.state === "PENDING" && item.kind) {
        pendingKindForHeader = item.kind;
        break;
      }
    }
    const pendingHeading = pendingKindForHeader
      ? approvalDefaultHeading({ kind: pendingKindForHeader, effectiveState: "PENDING" })
      : null;
    const headerTitleText =
      scenarioNameForHeader ||
      (pendingHeading ? t(pendingHeading.titleKey) : "") ||
      t("wbDefaultNoScenario");
    const title = el("h1", {
      className: "ac-workspace-title",
      id: "consoleWorkspaceTitle",
      attrs: { tabindex: "-1", "data-raw-title": titleInfo.title || "" },
      text: headerTitleText,
    });
    const badges = el("div", {
      className: "ac-workspace-badges",
      id: "consoleWorkspaceBadges",
    });
    // Minimal title+state row: only the phase badge. Goal/maker-checker/approval
    // detail live once in the meta line / approval chip / Overview cards.
    badges.append(phaseBadge(task.phase));
    const titleRow = el("div", { className: "ac-workspace-title-row" }, [title, badges]);

    const pendingApprovals = Array.isArray(task.approvals)
      ? task.approvals.filter((item) => item && item.state === "PENDING")
      : [];
    const approvalWrap = el("div", {
      className: "ac-workspace-approval",
      id: "consoleWorkspaceApproval",
      attrs: { "data-approval-pending": approval ? "true" : "false" },
      hidden: true,
    });
    if (approval) {
      const kindText = cleanText(approval.kind || "APPROVAL", 32);
      const stateText = approvalStateLabel(approval.state, t);
      const required = boundedCount(approval.requiredApprovals, 1) || 1;
      const recorded = boundedCount(approval.decisionCount, 0);
      const remaining = Number.isFinite(Number(approval.approvalsRemaining))
        ? Math.max(0, Math.trunc(Number(approval.approvalsRemaining)))
        : Math.max(0, required - recorded);
      const quorum =
        required > 1 || recorded > 0
          ? t("workspaceQuorum", { recorded, required })
          : "";
      const countdownNode =
        approval.state === "PENDING" && remaining > 0
          ? el("span", {
              className: "ac-row-id",
              attrs: {
                "data-countdown": "workspace",
                "data-approval-id": cleanText(approval.approvalId || approvalId, 64),
                "data-remaining-seconds": String(approval.remainingSeconds ?? ""),
                "data-deadline": countdownDeadlineAttr(approval.remainingSeconds),
              },
              text: wbHumanDeadlineText(Math.max(0, Math.trunc(Number(approval.remainingSeconds) || 0))),
            })
          : null;
      approvalWrap.hidden = false;
      approvalWrap.dataset.approvalId = cleanText(approval.approvalId || approvalId, 64);
      approvalWrap.dataset.approvalState = approval.state || "";
      appendClean(
        approvalWrap,
        workspaceBadge(
          t("workspaceApprovalBadge", { kind: kindText, state: stateText }),
          approval.state === "PENDING" ? "waiting" : approval.state === "DECIDED" ? "done" : "idle"
        ),
        el("code", {
          className: "ac-row-id",
          attrs: { "data-approval-ref": "workspace" },
          text: cleanText(approval.approvalId || approvalId, 64),
        }),
        quorum ? el("span", { className: "ac-row-id", text: quorum }) : null,
        countdownNode
      );
    } else if (approvalId) {
      approvalWrap.hidden = false;
      approvalWrap.dataset.approvalId = cleanText(approvalId, 64);
      approvalWrap.dataset.approvalState = "";
      approvalWrap.append(
        workspaceBadge(t("workspaceApproval"), "idle"),
        el("code", { className: "ac-row-id", attrs: { "data-approval-ref": "workspace" }, text: cleanText(approvalId, 64) })
      );
    }

    const scenarioLabel = scenarioLabelFor(task);
    const issueOrigin = issueOriginOf(task.issueOrigin);
    const issueWrap = el("div", {
      className: "ac-workspace-meta-item ac-workspace-issue",
      id: "consoleWorkspaceIssue",
      attrs: { "data-issue-origin": issueOrigin ? "true" : "false" },
      hidden: !issueOrigin,
    });
    if (issueOrigin) {
      issueWrap.append(el("span", { text: `${t("workspaceIssue")}: ` }));
      const issue = issueElement(task.issueOrigin, { compact: true });
      if (issue) issueWrap.append(issue);
      if (issueOrigin.title) {
        issueWrap.append(el("span", { text: ` · ${wbSingleLine(issueOrigin.title, 120)}` }));
      }
    }
    const scenarioWrap = el("div", {
      className: "ac-workspace-meta-item ac-workspace-scenario",
      id: "consoleWorkspaceScenario",
      attrs: { "data-scenario": scenarioLabel || "" },
      hidden: !scenarioLabel,
    });
    if (scenarioLabel) {
      scenarioWrap.textContent = t("badgeScenario", { name: scenarioLabel });
    }

    const listRow = readTaskList().find((item) => item && item.taskId === task.taskId);
    const timeTask = {
      updatedAt: task.updatedAt || (listRow && listRow.updatedAt) || "",
      createdAt: task.createdAt || (listRow && listRow.createdAt) || "",
    };
    const runId = task.currentRunId || "";
    const epoch = task.currentRunEpoch || "";
    const nodeId = task.currentRunNodeId || "";
    const runBits = [
      runId ? `run ${wbSingleLine(runId, 64)}` : "",
      epoch ? `epoch ${wbSingleLine(epoch, 32)}` : "",
      nodeId ? `node ${wbSingleLine(nodeId, 64)}` : "",
    ].filter(Boolean);
    const meta = el("div", { className: "ac-workspace-meta", id: "consoleWorkspaceMeta" });
    appendClean(
      meta,
      el("span", { className: "ac-workspace-meta-item", text: `${t("workspaceCreator")}: ${cleanText(task.creator || "—", 96)}` }),
      scenarioWrap,
      issueWrap,
      runBits.length ? el("span", { className: "ac-workspace-meta-item", attrs: { "data-wb-meta": "run" }, text: runBits.join(" · ") }) : null,
      el("span", {
        className: "ac-workspace-meta-item",
        attrs: { "data-wb-meta": "task" },
        text: `${t("workspaceTaskLabel")} ${cleanText(taskId, 120)} · ${t("workspaceRev", { rev: cleanText(task.rev || "?", 32) })}`,
      }),
      timeTask.updatedAt || timeTask.createdAt
        ? el("span", { className: "ac-workspace-meta-item", attrs: { "data-wb-meta": "updated" }, text: timeLabel(timeTask, t) })
        : null
    );

    // Stage 8: the default workspace header is Back + human task title only.
    // The old technical meta/badges/approval block stay in the DOM (hidden) as
    // compatibility anchors and are repeated human-readably in Technical details.
    badges.hidden = true;
    approvalWrap.hidden = true;
    meta.hidden = true;
    const deepLinkKind = state.workspace && state.workspace.approvalId ? "approval" : "task";
    const pendingExecutable = pendingApprovals.some((item) => item.executable === true);
    const noteBits = [];
    if (pendingApprovals.length && !pendingExecutable) noteBits.push(t("workspaceNotExecutable"));
    const note = el("p", {
      className: "ac-workspace-note",
      id: "consoleWorkspaceNote",
      attrs: {
        "data-deep-link": "false",
        "data-compact": "true",
        hidden: noteBits.length === 0,
      },
      text: noteBits.join(" "),
    });
    // Deep-link source is a one-time, dismissible inline notice (session state),
    // never a permanent banner and never inside #consoleWorkspaceNote.
    const deepLinkNotice =
      deepLink && !state.deepLinkNoticeDismissed
        ? el("div", {
            className: "ac-deeplink-notice",
            id: "consoleDeepLinkNotice",
            attrs: { role: "status", "aria-live": "polite", "data-deep-link-kind": deepLinkKind },
          }, [
            el("span", {
              text: deepLinkKind === "approval" ? t("workspaceDeepLinkNotice") : t("workspaceDeepLinkTaskNotice"),
            }),
            el("button", {
              className: "ac-btn ac-btn-ghost ac-btn-sm",
              id: "consoleDeepLinkDismiss",
              attrs: { type: "button", "data-action": "dismiss-deep-link", "data-focus-key": "deeplink-dismiss" },
              text: t("deepLinkDismiss"),
            }),
          ])
        : null;
    container.replaceChildren(...[titleRow, deepLinkNotice, badges, approvalWrap, meta, note].filter(Boolean));
  }

  return { renderCreateWorkspaceDetails, renderTaskWorkspaceDetails };
}
