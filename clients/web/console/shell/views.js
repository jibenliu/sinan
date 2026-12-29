import { el, byId, setText, clear } from "../core/dom.js";
import { cleanText, formatTime, boundedCount } from "../core/format.js";
import { phaseLabelFor } from "../core/i18n.js";
import {
  errorBlock, safeErrorText, loadingBlock, emptyBlock, makeBadge, stableSignatureValue,
  captureFocusSnapshot, restoreFocusAndScroll,
} from "./dom.js";
import { t, locale, applyTranslations } from "./language.js";
import { viewTitleKey, viewSubtitleKey } from "./navigation.js";
import { roleSourceLabel } from "./session.js";

function metricCard(key, label, value, sub = "") {
  return el(
    "div",
    { className: "ac-metric", attrs: { "data-metric": key } },
    [
      el("p", { className: "ac-metric-label", text: label }),
      el("p", { className: "ac-metric-value", text: String(value) }),
      sub ? el("p", { className: "ac-metric-sub", text: sub }) : null,
    ]
  );
}

export function createViews({
  readView, bridge, resolveRowTitle, needsTitleTask, updateWorkspace, ensureWizard,
  needsViewContent, taskViewsContent, syncCountdownDeadlines, updateCountdownsInPlace,
  updateGeneratedAtLabel, isBooted, loadNodes, scheduleTitlesForView,
}) {
  function overviewViewContent() {
    const state = readView();
    const wrapper = el("div", { id: "consoleOverview", attrs: { "data-overview": "true" } });
    const overview = state.overview || {};
    const data =
      overview.data && overview.data.projectId === state.project
        ? overview.data
        : null;
    const stale = Boolean(data && overview.error);
    if (overview.error && !data) {
      wrapper.append(
        errorBlock(safeErrorText(overview.error), { retryAction: "refresh-overview" })
      );
      return wrapper;
    }
    if (!data) {
      if (overview.loading || !overview.attempted) {
        wrapper.append(loadingBlock(t("loadingOverview"), "overview"));
      } else {
        wrapper.append(emptyBlock("overview", t("emptyTitle"), t("emptyOverview")));
      }
      return wrapper;
    }
    const tasks = data.tasks || {};
    const approvals = data.approvals || {};
    const decisions = approvals.decisions || {};
    const nodes = data.nodes || {};
    const notifications = data.notifications || {};
    const evidence = data.evidence || {};
    const controls = data.controls || {};
    const meta = el("div", { className: "ac-overview-meta" });
    meta.append(
      el("span", {
        id: "consoleOverviewGeneratedAt",
        attrs: { "data-generated-at": cleanText(data.generatedAt || "", 64) },
        text: `${t("overviewGeneratedAt", {
          time: formatTime(data.generatedAt) || t("statusUnknown"),
        })} · ${cleanText(data.projectId || state.project, 64)}`,
      }),
      el("span", { text: t("overviewReadOnly") })
    );
    wrapper.append(meta);
    if (stale) {
      wrapper.append(
        el("div", {
          className: "ac-banner",
          attrs: { "data-tone": "warning", "data-state": "stale" },
          text: `${t("overviewStale")} ${safeErrorText(overview.error)}`,
        })
      );
    }
    const totalTasks = boundedCount(tasks.total, 0);
    const totalApprovals = boundedCount(approvals.total, 0);
    if (totalTasks === 0 && totalApprovals === 0) {
      wrapper.append(emptyBlock("overview", t("emptyTitle"), t("emptyOverview")));
    }
    const grid = el("div", { className: "ac-metric-grid", id: "consoleOverviewMetrics" });
    grid.append(
      metricCard(
        "tasks",
        t("overviewMetricTasks"),
        totalTasks,
        `${t("overviewMetricLast24h")}: ${boundedCount(tasks.last24h, 0)} · ${t("overviewMetricLast7d")}: ${boundedCount(tasks.last7d, 0)}`
      ),
      metricCard(
        "maker-checker",
        t("overviewMetricMakerChecker"),
        boundedCount(tasks.makerCheckerRequired, 0)
      ),
      metricCard(
        "issues",
        t("overviewMetricIssues"),
        boundedCount(tasks.issueLinked, 0)
      ),
      metricCard(
        "pending-approvals",
        t("overviewMetricPendingApprovals"),
        boundedCount(approvals.pending, 0),
        `${t("overviewMetricPartiallyApproved")}: ${boundedCount(approvals.partiallyApproved, 0)} · ${t("overviewMetricDecisionRecords")}: ${boundedCount(decisions.recorded, 0)}`
      ),
      metricCard(
        "queue",
        t("overviewMetricQueue"),
        Array.isArray(data.queue) ? data.queue.length : 0,
        `${t("overviewMetricProjectPending")}: ${boundedCount(data.projectPendingApprovals, 0)}${
          data.queueTruncated ? ` · ${t("overviewMetricQueueTruncated", { limit: boundedCount(data.queueLimit, 20) })}` : ""
        }`
      ),
      metricCard(
        "nodes",
        t("overviewMetricNodes"),
        `${boundedCount(nodes.online, 0)} / ${boundedCount(nodes.total, 0)}`,
        `${t("nodesOffline")}: ${boundedCount(nodes.offline, 0)}`
      ),
      metricCard(
        "notifications",
        t("overviewMetricNotifications"),
        boundedCount(notifications.total, 0)
      ),
      metricCard(
        "evidence",
        t("overviewMetricEvidence"),
        boundedCount(evidence.evidenceBundles, 0),
        `${t("overviewMetricHandoffs")}: ${boundedCount(evidence.handoffs, 0)} · ${t("overviewMetricDecisionRecords")}: ${boundedCount(decisions.total, 0)}`
      )
    );
    wrapper.append(grid);
    // Phase distribution (real byPhase only; no derived SOP stages).
    const phases = tasks.byPhase && typeof tasks.byPhase === "object" ? tasks.byPhase : {};
    const phaseKeys = Object.keys(phases).filter((key) => boundedCount(phases[key], 0) > 0);
    if (phaseKeys.length) {
      const phaseList = el("ul", { className: "ac-phase-list", attrs: { "aria-label": t("overviewMetricByPhase") } });
      for (const key of phaseKeys) {
        phaseList.append(
          el("li", {
            className: "ac-phase-item",
            text: `${phaseLabelFor(locale, key)} ${boundedCount(phases[key], 0)}`,
            dataset: { phase: key },
          })
        );
      }
      wrapper.append(
        el("div", { className: "ac-section" }, [
          el("h2", { className: "ac-section-title", text: t("overviewMetricByPhase") }),
          phaseList,
        ])
      );
    }
    const accessBits = [];
    if (data.access && typeof data.access === "object") {
      accessBits.push(
        data.access.canApproveMakerChecker
          ? t("overviewAccessYes")
          : t("overviewAccessNo")
      );
      if (data.access.projectScopedRole) {
        accessBits.push(
          t("overviewProjectScopedRole", {
            role: cleanText(data.access.projectScopedRole, 64),
          })
        );
      }
    }
    const noteParts = [t("overviewReadOnly"), t("overviewPartialNote", { limit: boundedCount(data.queueLimit, 20) })];
    if (accessBits.length) noteParts.push(accessBits.join(" · "));
    wrapper.append(
      el("p", { className: "ac-section-hint", attrs: { "data-overview-note": "true" }, text: noteParts.join(" ") })
    );
    return wrapper;
  }

  function nodesViewContent() {
    const state = readView();
    const wrapper = el("div", { id: "consoleNodes" });
    const nodes = state.nodes || { status: "idle", items: [], error: "" };
    if (
      (nodes.status === "loading" ||
        nodes.status === "idle" ||
        (nodes.project && nodes.project !== state.project)) &&
      !(nodes.items.length && nodes.project === state.project)
    ) {
      wrapper.append(loadingBlock(t("loadingNodes"), "nodes"));
      return wrapper;
    }
    if (nodes.status === "error") {
      wrapper.append(errorBlock(safeErrorText(nodes.error), { retryAction: "refresh-nodes" }));
      return wrapper;
    }
    const items = Array.isArray(nodes.items) ? nodes.items : [];
    if (!items.length) {
      wrapper.append(
        emptyBlock(
          "nodes",
          t("emptyTitle"),
          t("emptyNodes"),
          el("button", {
            className: "ac-button",
            attrs: { type: "button", "data-action": "refresh-nodes" },
            text: t("nodesRefresh"),
          })
        )
      );
      return wrapper;
    }
    const online = items.filter((node) => node && node.online === true).length;
    const head = el("div", { className: "ac-section-head" }, [
      el("h2", { className: "ac-section-title", text: t("nodesTitle") }),
      el("p", {
        className: "ac-section-hint",
        text: t("nodesOnlineCount", { online, total: items.length }),
      }),
    ]);
    const list = el("div", {
      className: "ac-list",
      attrs: { "data-node-list": "true", "aria-label": t("nodesListLabel") },
    });
    for (const node of items) {
      if (!node || typeof node !== "object") continue;
      const nodeId = cleanText(node.nodeId, 128) || "?";
      const onlineState = node.online === true;
      const harness = cleanText(
        node.environment && node.environment.harness
          ? node.environment.harness
          : node.harness || "",
        32
      );
      const capability = cleanText(node.capabilityRef || node.capability || "", 64);
      const lastSeen = formatTime(node.lastSeen);
      const host = node.host && typeof node.host === "object" ? node.host : null;
      const title = el("div", { className: "ac-node-title" }, [
        el("span", { className: "ac-node-dot", attrs: { "data-online": onlineState ? "true" : "false", "aria-hidden": "true" } }),
        el("span", { text: nodeId }),
        makeBadge(
          onlineState ? t("nodesOnline") : t("nodesOffline"),
          onlineState ? "done" : "idle"
        ),
      ]);
      const meta = el("div", { className: "ac-node-meta" }, [
        harness ? el("span", { text: `${t("nodesHarness")}: ${harness}` }) : null,
        capability ? el("span", { text: `${t("nodesCapability")}: ${capability}` }) : null,
        host && (host.hostLabel || host.sourceLabel)
          ? el("span", {
              attrs: {
                "data-node-host": String(host.hostLabel || ""),
                "data-node-source": String(host.sourceLabel || ""),
              },
              text: `${t("nodesHost")}: ${[host.hostLabel, host.sourceLabel].filter(Boolean).join(" · ")}`,
            })
          : null,
        el("span", { text: `${t("nodesLastSeen")}: ${lastSeen || t("timeUnknown")}` }),
      ]);
      list.append(
        el(
          "article",
          {
            className: "ac-node-row",
            attrs: {
              "data-node-id": nodeId,
              "data-online": onlineState ? "true" : "false",
            },
          },
          [el("div", { className: "ac-row-main" }, [title, meta])]
        )
      );
    }
    wrapper.append(head, list);
    return wrapper;
  }

  function settingsIdentityPanel() {
    const state = readView();
    const identity = state.identity || {};
    const trusted = identity.mode === "trusted-header";
    const dev = identity.mode === "dev";
    const modeText = trusted
      ? t("identityTrusted")
      : dev
        ? t("identityDev")
        : t("identityUnknown");
    const children = [
      el("h2", { className: "ac-panel-title", text: t("settingsIdentity") }),
      el("p", {
        className: "ac-panel-body",
        text: trusted
          ? t("actorReadOnly")
          : dev
            ? t("actorDevHint")
            : t("actorUnknownHint"),
      }),
      el("dl", { className: "ac-kv" }, [
        el("dt", { text: t("identityLabel") }),
        el("dd", {
          text: modeText,
          attrs: { "data-identity-mode": identity.mode || "" },
        }),
        el("dt", { text: t("actorLabel") }),
        el("dd", { text: cleanText(state.actor || "—", 128) }),
        el("dt", { text: t("rolesLabel") }),
        el("dd", {
          text:
            Array.isArray(identity.roles) && identity.roles.length
              ? identity.roles.join(", ")
              : t("rolesNone"),
        }),
        el("dt", { text: t("projectsLabel") }),
        el("dd", {
          text:
            Array.isArray(identity.projects) && identity.projects.length
              ? identity.projects.join(", ")
              : t("projectsNone"),
        }),
        trusted
          ? el("dt", { text: t("settingsRoleSourceLabel") })
          : null,
        trusted
          ? el("dd", {
              text: `${roleSourceLabel(identity.rolesSource)}${
                identity.groupRolePrefix
                  ? ` · ${t("settingsGroupPrefix", {
                      prefix: cleanText(identity.groupRolePrefix, 32),
                    })}`
                  : ""
              }`,
            })
          : null,
      ]),
    ];
    if (dev) {
      const actorInput = el("input", {
        id: "consoleActor",
        className: "ac-input",
        attrs: {
          type: "text",
          value: state.actor || "",
          autocomplete: "off",
          "aria-label": t("actorInputAria"),
          "data-i18n-aria": "actorInputAria",
        },
      });
      children.push(
        el("div", { className: "ac-field" }, [
          el("label", { attrs: { for: "consoleActor" }, text: t("settingsDevActor") }),
          actorInput,
          el(
            "button",
            {
              className: "ac-button",
              id: "consoleApplyActor",
              attrs: { type: "button", "data-action": "apply-actor" },
              text: t("settingsApplyActor"),
            }
          ),
        ])
      );
    }
    return el("section", { className: "ac-panel", attrs: { "data-settings-panel": "identity" } }, children);
  }

  function settingsViewContent() {
    const state = readView();
    const wrapper = el("div", { id: "consoleSettings", className: "ac-settings-grid" });
    const identity = state.identity || {};
    const trusted = identity.mode === "trusted-header";
    // Project
    const projectInput = el("input", {
      id: "consoleSettingsProject",
      className: "ac-input",
      attrs: {
        type: "text",
        value: state.project,
        autocomplete: "off",
        spellcheck: "false",
        "data-setting": "project",
        "aria-label": t("projectInputAria"),
        "data-i18n-aria": "projectInputAria",
      },
    });
    const projectPanel = el("section", { className: "ac-panel" }, [
      el("h2", { className: "ac-panel-title", text: t("settingsProject") }),
      el("p", { className: "ac-panel-body", text: t("settingsProjectHint") }),
      el("div", { className: "ac-field" }, [
        el("label", { attrs: { for: "consoleSettingsProject" }, text: t("projectLabel") }),
        projectInput,
      ]),
    ]);
    // Language
    const langPanel = el("section", { className: "ac-panel" }, [
      el("h2", { className: "ac-panel-title", text: t("settingsLanguage") }),
      el("p", { className: "ac-panel-body", text: t("settingsLanguageHint") }),
      el("div", { className: "ac-segmented", attrs: { role: "group", "aria-label": t("languageLabel") } }, [
        el("button", {
          attrs: {
            type: "button",
            "data-lang-choice": "zh",
            "aria-pressed": locale === "zh" ? "true" : "false",
          },
          text: "中文",
          dataset: { langChoice: "zh" },
        }),
        el("button", {
          attrs: {
            type: "button",
            "data-lang-choice": "en",
            "aria-pressed": locale === "en" ? "true" : "false",
          },
          text: "English",
          dataset: { langChoice: "en" },
        }),
      ]),
    ]);
    // Theme
    const themePanel = el("section", { className: "ac-panel" }, [
      el("h2", { className: "ac-panel-title", text: t("settingsTheme") }),
      el("p", { className: "ac-panel-body", text: t("settingsThemeHint") }),
      el("div", { className: "ac-segmented", attrs: { role: "group", "aria-label": t("themeLabel") } }, [
        el("button", {
          attrs: {
            type: "button",
            "data-theme-choice": "light",
            "aria-pressed": state.themePref === "light" ? "true" : "false",
          },
          text: t("themeToggleLight"),
        }),
        el("button", {
          attrs: {
            type: "button",
            "data-theme-choice": "dark",
            "aria-pressed": state.themePref === "dark" ? "true" : "false",
          },
          text: t("themeToggleDark"),
        }),
        el("button", {
          attrs: {
            type: "button",
            "data-theme-choice": "system",
            "aria-pressed": state.themePref === "system" ? "true" : "false",
          },
          text: t("themeToggleSystem"),
        }),
      ]),
    ]);
    // Refresh / queue
    const autoRefresh = el("input", {
      id: "consoleSettingsAutoRefresh",
      attrs: {
        type: "checkbox",
        "data-setting": "auto-refresh",
        checked: state.autoRefresh ? "checked" : undefined,
      },
    });
    autoRefresh.checked = state.autoRefresh === true;
    const approverQueue = el("input", {
      id: "consoleSettingsApproverQueue",
      attrs: {
        type: "checkbox",
        "data-setting": "approver-queue",
        checked: state.approverQueue ? "checked" : undefined,
      },
    });
    approverQueue.checked = state.approverQueue === true;
    const behaviorPanel = el("section", { className: "ac-panel" }, [
      el("h2", { className: "ac-panel-title", text: t("settingsAutoRefresh") }),
      el("p", { className: "ac-panel-body", text: t("settingsAutoRefreshHint") }),
      el("label", { className: "ac-toggle", attrs: { for: "consoleSettingsAutoRefresh" } }, [
        autoRefresh,
        el("span", { text: state.autoRefresh ? t("settingsAutoRefreshOn") : t("settingsAutoRefreshOff") }),
      ]),
      el("h2", { className: "ac-panel-title", text: t("settingsApproverQueue") }),
      el("p", { className: "ac-panel-body", text: t("settingsApproverQueueHint") }),
      el("label", { className: "ac-toggle", attrs: { for: "consoleSettingsApproverQueue" } }, [
        approverQueue,
        el("span", { text: state.approverQueue ? t("approverQueueActive") : t("myTasks") }),
      ]),
    ]);
    // Storage
    const storagePanel = el("section", { className: "ac-panel" }, [
      el("h2", { className: "ac-panel-title", text: t("settingsClear") }),
      el("p", { className: "ac-panel-body", text: t("settingsClearHint") }),
      state.storageAvailable
        ? null
        : el("p", { className: "ac-panel-body", text: t("settingsStorageDisabled") }),
      el("button", {
        className: "ac-button ac-subtle",
        id: "consoleClearPrefs",
        attrs: { type: "button", "data-action": "clear-prefs" },
        text: t("settingsClear"),
      }),
      el("div", { className: "ac-notice", id: "consoleSettingsNotice", attrs: { role: "status", "aria-live": "polite" } }),
    ]);
    // Assemble: identity, project, language, theme, behavior, storage
    wrapper.append(
      settingsIdentityPanel(),
      projectPanel,
      langPanel,
      themePanel,
      behaviorPanel,
      storagePanel
    );
    return wrapper;
  }

  function advancedViewContent() {
    const state = readView();
    const wrapper = el("div", { id: "consoleAdvanced", className: "ac-settings-grid" });
    const legacyUrl = bridge ? bridge.legacyUrl() : "/?legacy=1";
    wrapper.append(
      el("section", { className: "ac-panel" }, [
        el("h2", { className: "ac-panel-title", text: t("advancedLegacyTitle") }),
        el("p", { className: "ac-panel-body", text: t("advancedLegacyBody") }),
        el("a", {
          className: "ac-button ac-primary",
          id: "consoleAdvancedLegacyLink",
          attrs: { href: legacyUrl, "data-action": "open-legacy-link" },
          text: t("advancedOpenLegacy"),
        }),
        el("p", { className: "ac-panel-body", text: t("advancedOpenLegacyHint") }),
        el("button", {
          className: "ac-button",
          attrs: { type: "button", "data-action": "new-task" },
          text: t("advancedLegacyCreate"),
        }),
      ]),
      el("section", { className: "ac-panel" }, [
        el("h2", { className: "ac-panel-title", text: t("advancedBridgeTitle") }),
        el("p", { className: "ac-panel-body", text: t("advancedBridgeBody") }),
        el("dl", { className: "ac-kv" }, [
          el("dt", { text: "ACBridge" }),
          el("dd", { text: bridge ? bridge.version || "1.0" : "unavailable" }),
          el("dt", { text: t("navInProgress") }),
          el("dd", { text: String(state.tasks.length) }),
          el("dt", { text: t("navNeedsYou") }),
          el("dd", { text: String(state.needsRows.length) }),
        ]),
        el("button", {
          className: "ac-button",
          attrs: { type: "button", "data-action": "refresh" },
          text: t("advancedRefresh"),
        }),
      ])
    );
    return wrapper;
  }

  function viewActions(view) {
    const state = readView();
    const actions = [];
    if (view === "needs" || view === "tasks" || view === "progress" || view === "done") {
      actions.push(
        el("button", {
          className: "ac-button",
          id: "consoleApproverQueueButton",
          attrs: {
            type: "button",
            "data-action": "toggle-approver-queue",
            "aria-pressed": state.approverQueue ? "true" : "false",
            title: t("approverQueueHint"),
          },
          text: state.approverQueue ? t("myTasks") : t("approverQueue"),
        })
      );
    }
    if (view === "overview") {
      actions.push(
        el("button", {
          className: "ac-button",
          id: "consoleRefreshOverview",
          attrs: { type: "button", "data-action": "refresh-overview" },
          text: t("overviewRefresh"),
        })
      );
    }
    if (view === "nodes") {
      actions.push(
        el("button", {
          className: "ac-button",
          id: "consoleRefreshNodes",
          attrs: { type: "button", "data-action": "refresh-nodes" },
          text: t("nodesRefresh"),
        })
      );
    }
    if (view === "advanced") {
      actions.push(
        el("button", {
          className: "ac-button",
          id: "consoleAdvancedRefresh",
          attrs: { type: "button", "data-action": "refresh" },
          text: t("advancedRefresh"),
        })
      );
    }
    return actions;
  }

  function viewSignature(view) {
    const state = readView();
    if (view === "create") {
      // The wizard owns its own state and re-renders; background task/overview
      // polling must never rebuild it.
      return JSON.stringify({
        view: "create",
        locale: locale,
        project: state.project,
      });
    }
    const base = {
      view,
      locale: locale,
      project: state.project,
      actor: state.actor,
      approverQueue: state.approverQueue,
      loadingTasks: state.loadingTasks,
      loadingOverview: state.loadingOverview,
      overviewError: state.overview.error || "",
      overviewProject: state.overview.projectId || "",
      overviewData: stableSignatureValue(state.overview.data || null),
      taskCount: state.tasks.length,
      tasks: state.tasks.map((task) => ({
        id: task.taskId,
        rev: task.rev,
        phase: task.phase,
        pending: task.pendingApprovalCount,
        executable: task.pendingApprovalExecutable,
        maker: task.makerCheckerRequired,
        required: task.requiredApprovals,
        scenario: task.scenarioPackId,
        scenarioVersion: task.scenarioPackVersion,
        issue: task.issueOrigin || null,
        title: resolveRowTitle(task).title,
        source: resolveRowTitle(task).source,
        updatedAt: task.updatedAt || "",
      })),
      needs: state.needsRows.map((row) => ({
        taskId: row.taskId,
        approvalId: row.approvalId,
        kind: row.kind,
        phase: row.phase,
        state: row.state,
        required: row.requiredApprovals,
        count: row.decisionCount,
        maker: row.makerCheckerRequired,
        creator: row.creator,
        scenario: row.scenarioPackId,
        issue: row.issueOrigin || null,
        title: resolveRowTitle(needsTitleTask(row), row.taskId).title,
      })),
      page: state.tasksPage || {},
      loadingMore: state.loadingMore === true,
    };
    if (view === "settings") {
      return JSON.stringify({
        view,
        locale: locale,
        theme: state.themePref,
        project: state.project,
        actor: state.actor,
        identity: state.identity,
        autoRefresh: state.autoRefresh,
        approverQueue: state.approverQueue,
        storageAvailable: state.storageAvailable,
      });
    }
    if (view === "nodes") {
      return JSON.stringify({
        view,
        locale: locale,
        project: state.project,
        nodes: state.nodes,
        connection: state.connection,
      });
    }
    if (view === "overview") {
      return JSON.stringify({
        view,
        locale: locale,
        project: state.project,
        overview: state.overview,
        connection: state.connection,
      });
    }
    if (view === "advanced") {
      return JSON.stringify({
        view,
        locale: locale,
        identity: state.identity,
        project: state.project,
        tasks: state.tasks.length,
        needs: state.needsRows.length,
      });
    }
    return JSON.stringify(base);
  }

  function setViewHeader(view) {
    const titleEl = byId("consoleViewTitle");
    const subtitleEl = byId("consoleViewSubtitle");
    if (titleEl) setText(titleEl, t(viewTitleKey(view)));
    if (subtitleEl) setText(subtitleEl, t(viewSubtitleKey(view)));
    const actionsEl = byId("consoleViewActions");
    if (actionsEl) {
      clear(actionsEl);
      for (const action of viewActions(view)) actionsEl.append(action);
    }
    const main = byId("consoleMain");
    if (main) {
      main.dataset.view = view;
      if (!main.hasAttribute("tabindex")) main.setAttribute("tabindex", "-1");
    }
  }

  let lastViewKey = "";

  function invalidateView() {
    lastViewKey = "";
  }

  function renderView({ force = false } = {}) {
    const state = readView();
    if (state.workspace || state.createMode) {
      updateWorkspace({ force });
      return;
    }
    const view = state.view;
    const signature = viewSignature(view);
    if (!force && signature === lastViewKey) return;
    lastViewKey = signature;
    setViewHeader(view);
    const container = byId("consoleView");
    if (!container) return;
    container.dataset.view = view;
    if (view === "create") {
      ensureWizard(container);
      return;
    }
    const previousView = container.dataset.view || "";
    const focusSnapshot = captureFocusSnapshot(container, previousView);
    let content;
    if (view === "needs") content = needsViewContent();
    else if (view === "tasks") content = taskViewsContent("tasks");
    else if (view === "progress") content = taskViewsContent("progress");
    else if (view === "done") content = taskViewsContent("done");
    else if (view === "overview") content = overviewViewContent();
    else if (view === "nodes") content = nodesViewContent();
    else if (view === "settings") content = settingsViewContent();
    else if (view === "advanced") content = advancedViewContent();
    else content = needsViewContent();
    container.replaceChildren(content);
    applyTranslations(container);
    restoreFocusAndScroll(container, focusSnapshot, view);
    syncCountdownDeadlines();
    updateCountdownsInPlace();
    updateGeneratedAtLabel();
    if (
      isBooted() &&
      state.view === "nodes" &&
      (state.nodes.status === "idle" || state.nodes.project !== state.project)
    ) {
      loadNodes();
    }
    scheduleTitlesForView();
  }

  return { renderView, invalidateView };
}
