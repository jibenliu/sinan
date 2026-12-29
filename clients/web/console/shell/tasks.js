import { overviewQueueState, approvalQueueBadgeState } from "../core/control.js";
import { el } from "../core/dom.js";
import {
  cleanText, safeDeepLinkId, pendingBadgeText, makerCheckerBadgeText, timeLabel,
  quorumText, boundedCount, remainingText, needsYouTaskIds, groupTasks,
} from "../core/format.js";
import { groupLabelFor } from "../core/i18n.js";
import {
  phaseBadge, makeBadge, issueElement, emptyBlock, countdownDeadlineAttr, safeErrorText,
  loadingBlock,
} from "./dom.js";
import { t, locale } from "./language.js";

export function createTaskLists({ resolveRowTitle, scenarioLabelFor, needsTitleTask, readView }) {
  function taskRowElement(task, group) {
    const title = resolveRowTitle(task);
    const taskId = cleanText(task.taskId, 128);
    const pendingId =
      Array.isArray(task.pendingApprovalIds) && task.pendingApprovalIds.length
        ? safeDeepLinkId(String(task.pendingApprovalIds[0]))
        : "";
    const badges = el("div", { className: "ac-row-badges" });
    badges.append(phaseBadge(task.phase));
    const pendingText = pendingBadgeText(task, t);
    if (pendingText) {
      badges.append(
        makeBadge(
          pendingText,
          task.pendingApprovalExecutable ? "waiting" : "idle",
          t("reviewTaskHint")
        )
      );
    }
    const makerText = makerCheckerBadgeText(task, t);
    if (makerText) badges.append(makeBadge(makerText, "idle"));
    const scenario = scenarioLabelFor(task);
    if (scenario) badges.append(makeBadge(t("badgeScenario", { name: scenario }), "idle"));
    const issue = issueElement(task.issueOrigin, { compact: true });
    if (issue) badges.append(issue);
    const metaParts = [
      cleanText(task.goalVersion ? t("badgeGoal", { version: cleanText(task.goalVersion, 16) }) : "", 40),
      timeLabel(task, t),
    ].filter(Boolean);
    const actions = el("div", { className: "ac-row-actions" }, [
      el(
        "button",
        {
          className: "ac-button",
          attrs: {
            type: "button",
            "data-action": "review",
            "data-task-id": taskId,
            "data-approval-id": pendingId || undefined,
            "aria-label": `${t("review")} ${title.title}`,
            title: t("reviewTaskHint"),
          },
          text: t("review"),
        }
      ),
    ]);
    const main = el("div", { className: "ac-row-main" }, [
      el("div", { className: "ac-row-title-line" }, [
        el("h3", {
          className: "ac-row-title",
          attrs: { "data-task-title": "true", "data-title-source": title.source },
          text: title.title || t("titleUnknown"),
        }),
        el("span", { className: "ac-row-id", text: taskId }),
      ]),
      badges,
      el("div", { className: "ac-row-meta" }, [
        ...metaParts.map((part) => el("span", { text: part })),
        task.clientTaskId
          ? el("span", { text: cleanText(task.clientTaskId, 80) })
          : null,
      ]),
    ]);
    if (task.pendingApprovalCount > 0 && task.pendingApprovalExecutable === false) {
      main.append(el("div", { className: "ac-row-warning", text: t("workspaceNotExecutable") }));
    }
    return el(
      "article",
      {
        className: "ac-row",
        attrs: {
          "data-task-row": "true",
          "data-task-id": taskId,
          "data-group": group,
          "data-phase": task.phase || "",
          "data-approval-id": pendingId || undefined,
          "data-pending-count": String(
            Number.isFinite(Number(task.pendingApprovalCount))
              ? Math.max(0, Math.trunc(Number(task.pendingApprovalCount)))
              : 0
          ),
          "data-pending-executable":
            typeof task.pendingApprovalExecutable === "boolean"
              ? task.pendingApprovalExecutable
                ? "true"
                : "false"
              : "unknown",
          "aria-label": title.title || taskId,
        },
      },
      [main, actions]
    );
  }

  function taskGroupSection(group, tasks, { emptyKey, emptyTitle, emptyBody } = {}) {
    const label = groupLabelFor(locale, group);
    const hintKey =
      group === "needs"
        ? "groupNeedsYouHint"
        : group === "progress"
          ? "groupInProgressHint"
          : "groupDoneHint";
    const section = el("section", {
      className: "ac-section",
      attrs: { "data-group-section": group },
    });
    section.append(
      el("div", { className: "ac-section-head" }, [
        el("h2", { className: "ac-section-title" }, [
          el("span", { text: label }),
          el("span", { className: "ac-section-count", text: String(tasks.length) }),
        ]),
        el("p", { className: "ac-section-hint", text: t(hintKey) }),
      ])
    );
    if (!tasks.length) {
      section.append(
        emptyBlock(emptyKey || group, emptyTitle || t("emptyTasks"), emptyBody || t("emptyTasks"))
      );
    } else {
      const list = el("div", { className: "ac-list", attrs: { "data-task-list": group } });
      for (const task of tasks) list.append(taskRowElement(task, group));
      section.append(list);
    }
    return section;
  }

  function needsRowElement(row) {
    const task = needsTitleTask(row);
    const title = resolveRowTitle(task, row.taskId);
    const taskId = safeDeepLinkId(row.taskId) || cleanText(row.taskId, 128);
    const approvalId = safeDeepLinkId(row.approvalId) || cleanText(row.approvalId, 128);
    const badges = el("div", { className: "ac-row-badges" });
    badges.append(
      makeBadge(t("workspaceApproval"), "waiting"),
      phaseBadge(row.phase)
    );
    const quorum = quorumText(row, t);
    if (quorum) badges.append(makeBadge(quorum, "idle"));
    if (boundedCount(row.decisionCount, 0) > 0 && row.state !== "DECIDED") {
      badges.append(makeBadge(t("needsYouPartiallyApproved"), "warning"));
    }
    if (row.makerCheckerRequired === true) {
      const required = boundedCount(row.requiredApprovals, 1) || 1;
      badges.append(
        makeBadge(
          required > 1
            ? t("badgeMakerChecker", { count: required })
            : t("badgeMakerCheckerSingle"),
          "idle"
        )
      );
    }
    const scenario = row.scenarioPackId
      ? `${cleanText(row.scenarioPackId, 48)}${
          row.scenarioPackVersion ? `@${cleanText(row.scenarioPackVersion, 24)}` : ""
        }`
      : "";
    if (scenario) badges.append(makeBadge(t("badgeScenario", { name: scenario }), "idle"));
    const issue = issueElement(row.issueOrigin || (task && task.issueOrigin), {
      compact: false,
    });
    if (issue) badges.append(issue);
    const remaining = remainingText(row, t);
    const remainingNode = remaining
      ? el("span", {
          attrs: {
            "data-countdown": "needs",
            "data-approval-id": approvalId,
            "data-remaining-seconds": String(row.remainingSeconds ?? ""),
            "data-deadline": countdownDeadlineAttr(row.remainingSeconds),
          },
          text: remaining,
        })
      : null;
    const meta = [
      t("needsYouApprovalMeta", {
        kind: cleanText(row.kind || "APPROVAL", 32),
        taskId: cleanText(taskId, 64),
        approvalId: cleanText(approvalId, 64),
      }),
      row.creator ? t("needsYouCreator", { creator: cleanText(row.creator, 64) }) : "",
      remainingNode,
      // Queue items carry approval.createdAt (not task.updatedAt); label it as
      // Created rather than mislabelling it Updated.
      timeLabel({ updatedAt: row.updatedAt, createdAt: row.createdAt }, t),
    ].filter(Boolean);
    const actions = el("div", { className: "ac-row-actions" }, [
      el(
        "button",
        {
          className: "ac-button ac-primary",
          attrs: {
            type: "button",
            "data-action": "review",
            "data-task-id": taskId,
            "data-approval-id": approvalId,
            "aria-label": `${t("review")} ${title.title}`,
            title: t("reviewNeedsHint"),
          },
          text: t("review"),
        }
      ),
    ]);
    const main = el("div", { className: "ac-row-main" }, [
      el("div", { className: "ac-row-title-line" }, [
        el("h3", {
          className: "ac-row-title",
          attrs: { "data-task-title": "true", "data-title-source": title.source },
          text: title.title || t("titleUnknown"),
        }),
        el("span", { className: "ac-row-id", text: `${approvalId}` }),
      ]),
      badges,
      el(
        "div",
        { className: "ac-row-meta" },
        meta.map((part) => (typeof part === "string" ? el("span", { text: part }) : part))
      ),
    ]);
    return el(
      "article",
      {
        className: "ac-row",
        attrs: {
          "data-needs-row": "true",
          "data-task-id": taskId,
          "data-approval-id": approvalId,
          "data-kind": row.kind || "",
          "data-phase": row.phase || "",
          "data-state": row.state || "",
          "aria-label": `${t("workspaceApproval")} ${approvalId}`,
        },
      },
      [main, actions]
    );
  }

  function needsUnavailableBlock() {
    const state = readView();
    const message = safeErrorText(state.overview && state.overview.error);
    return el(
      "div",
      {
        className: "ac-error-box ac-needs-error",
        id: "consoleNeedsSectionError",
        attrs: {
          role: "alert",
          "data-state": "error",
          "data-needs-error": "unavailable",
          "data-code": "QUEUE_UNAVAILABLE",
        },
      },
      [
        el("span", { className: "ac-error-title", text: t("needsQueueUnavailable") }),
        el("span", { text: t("needsQueueUnavailableBody", { message }) }),
        el(
          "button",
          {
            className: "ac-button",
            id: "consoleNeedsSectionRetry",
            attrs: {
              type: "button",
              "data-action": "refresh",
              "data-needs-retry": "true",
            },
            text: t("retry"),
          }
        ),
      ]
    );
  }

  function needsSection() {
    const state = readView();
    const queueState = overviewQueueState({
      overview: state.overview,
      needsRows: state.needsRows,
      loadingOverview: state.loadingOverview,
    });
    const unavailable = queueState === "unavailable";
    const needsBadge = approvalQueueBadgeState({
      overview: state.overview,
      needsRows: state.needsRows,
      loadingOverview: state.loadingOverview,
      connection: state.connection,
    });
    const needsCountKnown = ["ok", "empty", "stale"].includes(needsBadge.state);
    const needsCountText = needsCountKnown ? String(needsBadge.count) : needsBadge.state === "loading" ? "…" : "—";
    const needsCountAria = needsBadge.state === "stale"
      ? t("needsBadgeStale", { count: String(needsBadge.count) })
      : needsBadge.state === "loading"
        ? t("needsBadgeLoading")
        : needsBadge.state === "offline"
          ? t("needsBadgeOffline")
          : needsBadge.state === "unavailable"
            ? t("needsBadgeUnavailable")
            : needsBadge.queueTotal > needsBadge.count
              ? t("needsBadgeAriaGap", { count: String(needsBadge.count), total: String(needsBadge.queueTotal) })
              : t("needsBadgeAria", { count: String(needsBadge.count) });
    const needsGap = needsCountKnown && needsBadge.queueTotal > needsBadge.count;
    const section = el("section", {
      className: "ac-section",
      attrs: {
        "data-section": "needs",
        "data-needs-state": queueState,
        "data-unavailable": unavailable ? "true" : "false",
      },
    });
    section.append(
      el("div", { className: "ac-section-head" }, [
        el("h2", { className: "ac-section-title" }, [
          el("span", { text: t("needsListLabel") }),
          el("span", {
            className: "ac-section-count",
            attrs: {
              "data-needs-count": "true",
              "data-unavailable": unavailable ? "true" : "false",
              "data-count-state": needsBadge.state,
              "data-queue-total": String(needsBadge.queueTotal),
              "aria-label": needsCountAria,
            },
            text: needsCountText,
          }),
          needsGap
            ? el("span", {
                className: "ac-section-gap",
                id: "consoleNeedsQueueGap",
                attrs: { "data-needs-queue-gap": "true" },
                text: t("needsQueueGap", { count: String(needsBadge.count), total: String(needsBadge.queueTotal) }),
              })
            : null,
        ].filter(Boolean)),
        el("p", { className: "ac-section-hint", text: t("needsYouSubtitle") }),
        el("button", {
          className: "ac-btn ac-btn-secondary ac-btn-sm",
          id: "consoleOpenNeedsDock",
          attrs: { type: "button", "data-action": "open-needs-dock" },
          text: t("needsOpenDock"),
        }),
      ])
    );
    if (queueState === "loading") {
      section.append(loadingBlock(t("needsYouLoading"), "needs"));
      return section;
    }
    if (queueState === "unavailable") {
      // Overview failed with no loaded data: show queue-unavailable + Retry,
      // never the normal "0 / No approvals are waiting" empty state.
      section.append(needsUnavailableBlock());
      return section;
    }
    if (queueState === "empty") {
      section.append(
        emptyBlock(
          "needs",
          t("emptyNeeds"),
          t("emptyNeedsHint"),
          el(
            "button",
            {
              className: "ac-button",
              attrs: { type: "button", "data-nav": "overview" },
              text: t("needsYouEmptyCta"),
            }
          )
        )
      );
      return section;
    }
    const list = el("div", {
      className: "ac-list",
      id: "consoleNeedsList",
      attrs: {
        "data-needs-list": "true",
        "aria-label": t("needsListLabel"),
        "data-i18n-aria": "needsListLabel",
      },
    });
    for (const row of state.needsRows) list.append(needsRowElement(row));
    section.append(list);
    const overviewData =
      state.overview &&
      state.overview.data &&
      state.overview.data.projectId === state.project
        ? state.overview.data
        : null;
    if (state.overview.error && overviewData) {
      section.append(
        el("p", {
          className: "ac-inline-note",
          attrs: { "data-tone": "warning", "data-needs-stale": "true" },
          text: t("needsStaleData", { error: safeErrorText(state.overview.error) }),
        })
      );
    }
    if (overviewData && overviewData.queueTruncated) {
      section.append(
        el("p", {
          className: "ac-inline-note",
          attrs: { "data-tone": "warning", "data-needs-truncated": "true" },
          text: t("needsQueueTruncated", {
            limit: boundedCount(overviewData.queueLimit, 20),
          }),
        })
      );
    }
    return section;
  }

  function taskViewsContent(view) {
    const state = readView();
    const needsIds = needsYouTaskIds(state.needsRows);
    const groups = groupTasks(state.tasks, { needsYouTaskIds: needsIds });
    const wrapper = el("div", { id: "consoleTaskList", attrs: { "data-task-list": "true" } });
    if (state.loadingTasks && !state.tasks.length) {
      wrapper.append(loadingBlock(t("loadingTasks"), "tasks"));
      return wrapper;
    }
    if (view === "tasks") {
      if (!state.tasks.length) {
        wrapper.append(emptyBlock("tasks", t("emptyTitle"), t("emptyTasks")));
        return wrapper;
      }
      wrapper.append(
        taskGroupSection("needs", groups.needs, {
          emptyKey: "needs-tasks",
          emptyTitle: t("emptyNeeds"),
          emptyBody: t("emptyNeedsHint"),
        }),
        taskGroupSection("progress", groups.progress, {
          emptyKey: "progress",
          emptyTitle: t("emptyProgress"),
          emptyBody: t("emptyProgress"),
        }),
        taskGroupSection("done", groups.done, {
          emptyKey: "done",
          emptyTitle: t("emptyDone"),
          emptyBody: t("emptyDone"),
        })
      );
      return wrapper;
    }
    const listTasks = view === "done" ? groups.done : groups.progress;
    if (!state.tasks.length) {
      wrapper.append(
        emptyBlock(
          view,
          t("emptyTitle"),
          view === "done" ? t("emptyDone") : t("emptyProgress")
        )
      );
      return wrapper;
    }
    if (!listTasks.length) {
      wrapper.append(
        emptyBlock(
          view,
          t("emptyTitle"),
          view === "done" ? t("emptyDone") : t("emptyProgress")
        )
      );
      return wrapper;
    }
    const section = taskGroupSection(
      view === "done" ? "done" : "progress",
      listTasks,
      {
        emptyKey: view,
        emptyTitle: view === "done" ? t("emptyDone") : t("emptyProgress"),
        emptyBody: view === "done" ? t("emptyDone") : t("emptyProgress"),
      }
    );
    wrapper.append(section);
    const page = state.tasksPage || {};
    if (page.hasMore) {
      const more = el("div", { className: "ac-page-actions", style: null }, [
        el("button", {
          className: "ac-button",
          id: "consoleLoadMore",
          attrs: {
            type: "button",
            "data-action": "load-more",
            disabled: state.loadingMore ? "disabled" : undefined,
          },
          text: state.loadingMore ? t("loading") : t("loadMore"),
        }),
      ]);
      wrapper.append(more);
    } else if (page.hasMore === true && !page.nextCursor) {
      wrapper.append(el("p", { className: "ac-section-hint", text: t("loadMoreUnavailable") }));
    }
    return wrapper;
  }

  function needsCtaRow() {
    const state = readView();
    const needsIds = needsYouTaskIds(state.needsRows);
    const groups = groupTasks(state.tasks, { needsYouTaskIds: needsIds });
    const cta = el("section", {
      className: "ac-section",
      attrs: { "data-section": "needs-cta" },
    });
    const row = el("div", { className: "ac-cta-row" });
    const link = (view, label, count, id = "") =>
      el(
        "button",
        {
          className: "ac-button",
          id: id || undefined,
          attrs: { type: "button", "data-nav": view },
        },
        [
          el("span", { text: label }),
          count === null || count === undefined
            ? null
            : el("span", { className: "ac-section-count", text: String(count) }),
        ].filter(Boolean)
      );
    row.append(
      link("tasks", t("viewAllTasks"), state.tasks.length, "consoleViewAllTasks"),
      link("in-progress", t("navInProgress"), groups.progress.length),
      link("done", t("navDone"), groups.done.length)
    );
    row.append(
      el(
        "button",
        {
          className: "ac-button ac-subtle",
          attrs: {
            type: "button",
            "data-action": "toggle-approver-queue",
            "aria-pressed": state.approverQueue ? "true" : "false",
          },
          text: state.approverQueue ? t("myTasks") : t("approverQueue"),
        }
      )
    );
    cta.append(
      el("div", { className: "ac-section-head" }, [
        el("h2", { className: "ac-section-title", text: t("needsCtaTitle") }),
        el("p", { className: "ac-section-hint", text: t("needsCtaHint") }),
      ]),
      row
    );
    return cta;
  }

  function needsViewContent() {
    // Needs you is approval-queue focused: server-actionable approvals only.
    // The full grouped task list lives on tasks / in-progress / done so rows are
    // never duplicated on the primary Needs-you screen.
    const wrapper = el("div", {});
    wrapper.append(needsSection());
    wrapper.append(needsCtaRow());
    return wrapper;
  }

  return { needsViewContent, taskViewsContent };
}
