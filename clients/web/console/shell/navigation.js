import { WORKBENCH_TABS } from "../core/control.js";
import { el, byId, clear } from "../core/dom.js";
import { iconNode } from "./dom.js";
import { t, locale, applyTranslations } from "./language.js";

const NAV_ITEMS = [
  { view: "needs-you", i18n: "navNeedsYou", hint: "navNeedsYouHint", glyph: "◉", group: "work", count: true, countKey: "needs" },
  { view: "in-progress", i18n: "navInProgress", hint: "navInProgressHint", glyph: "▶", group: "work", count: true, countKey: "progress" },
  { view: "done", i18n: "navDone", hint: "navDoneHint", glyph: "✓", group: "work", count: true, countKey: "done" },
  { view: "overview", i18n: "navOverview", hint: "overviewReadOnly", glyph: "▦", group: "system" },
  { view: "nodes", i18n: "navNodes", hint: "nodesSubtitle", glyph: "◈", group: "system" },
  { view: "settings", i18n: "navSettings", hint: "settingsSubtitle", glyph: "⚙", group: "system" },
  { view: "advanced", i18n: "navAdvanced", hint: "advancedSubtitle", glyph: "⌘", group: "system" },
];

const MOBILE_NAV_VIEWS = ["needs-you", "in-progress", "done", "overview", "settings"];

function viewTitleKey(view) {
  const map = {
    needs: "needsYouTitle",
    progress: "inProgressTitle",
    done: "doneTitle",
    tasks: "taskListLabel",
    overview: "overviewTitle",
    nodes: "nodesTitle",
    settings: "settingsTitle",
    advanced: "advancedTitle",
    create: "wizardTitle",
  };
  return map[view] || "needsYouTitle";
}

function viewSubtitleKey(view) {
  const map = {
    needs: "needsYouSubtitle",
    progress: "inProgressSubtitle",
    done: "doneSubtitle",
    tasks: "detailCacheNote",
    overview: "overviewSubtitle",
    nodes: "nodesSubtitle",
    settings: "settingsSubtitle",
    advanced: "advancedSubtitle",
    create: "wizardSubtitle",
  };
  return map[view] || "needsYouSubtitle";
}

/* Shell ------------------------------------------------------------------ */

function navButton(item, { mobile = false } = {}) {
  const button = el(
    "button",
    {
      className: "ac-nav-item",
      attrs: {
        type: "button",
        "data-nav": item.view,
        "data-mobile-nav": mobile ? "true" : undefined,
        title: t(item.hint),
      },
      dataset: { view: item.view },
    },
    [
      iconNode(item.glyph),
      el("span", { className: "ac-nav-label", attrs: { "data-i18n": item.i18n } }),
      item.count && item.countKey !== "needs"
        ? el("span", {
            className: "ac-nav-count",
            attrs: { "data-nav-count": item.countKey || item.view, hidden: true },
            text: "0",
          })
        : null,
    ]
  );
  return button;
}

function buildSidebar() {
  const aside = el("aside", {
    className: "ac-sidebar",
    id: "consoleSidebar",
    attrs: { "aria-label": t("sidebarLabel"), "data-i18n-aria": "sidebarLabel" },
  });
  const brand = el("div", { className: "ac-brand" }, [
    el("span", { className: "ac-brand-mark", attrs: { "aria-hidden": "true" }, text: "SN" }),
    el("span", { className: "ac-brand-text" }, [
      el("span", { className: "ac-brand-name", text: t("brand") }),
      el("span", {
        className: "ac-brand-sub",
        attrs: { "data-i18n": "brandSub" },
      }),
    ]),
  ]);
  // Stage 8: brand lives in the topbar (single brand mark); sidebar is nav only.
  // One navigation landmark for the sidebar; mobile nav is a separate,
  // distinctly labelled landmark so landmark-unique stays satisfied.
  const nav = el("nav", {
    className: "ac-nav",
    attrs: {
      "aria-label": t("sidebarLabel"),
      "data-i18n-aria": "sidebarLabel",
    },
  });
  for (const group of ["work", "system"]) {
    const labelKey = group === "work" ? "navGroupWork" : "navGroupSystem";
    nav.append(
      el("div", {
        className: "ac-nav-group-label",
        attrs: { "data-i18n": labelKey },
      })
    );
    for (const item of NAV_ITEMS.filter((entry) => entry.group === group && entry.view !== "advanced")) {
      // Stage 8: Advanced/Developer lives in the profile menu, not the default nav.
      nav.append(navButton(item));
    }
  }
  aside.append(nav);
  aside.append(
    el("div", { className: "ac-sidebar-footer" }, [
      el("span", { attrs: { "data-i18n": "footerNote" } }),
    ])
  );
  return aside;
}

function buildMain() {
  return el("main", {
    className: "ac-console-main",
    id: "consoleMain",
    attrs: { tabindex: "-1" },
  }, [
    el("div", { className: "ac-page-head" }, [
      el("div", {}, [
        el("h1", {
          className: "ac-page-title",
          id: "consoleViewTitle",
          attrs: { tabindex: "-1" },
        }),
        el("p", { className: "ac-page-subtitle", id: "consoleViewSubtitle" }),
      ]),
      el("div", { className: "ac-page-actions", id: "consoleViewActions" }),
    ]),
    el("div", {
      id: "consoleNotice",
      className: "ac-banner",
      hidden: true,
      attrs: {
        role: "status",
        "aria-live": "polite",
        "aria-atomic": "true",
      },
    }),
    el("div", { id: "consoleView" }),
  ]);
}

function buildWorkspaceShell() {
  const back = el("button", {
    className: "ac-btn ac-btn-ghost ac-btn-sm ac-workspace-action",
    id: "consoleBackButton",
    attrs: {
      type: "button",
      "data-action": "back",
      title: t("workspaceBackHint"),
      "data-i18n-title": "workspaceBackHint",
      "aria-label": t("backToTasks"),
      "data-i18n-aria": "backToTasks",
    },
  }, [
    el("span", { attrs: { "aria-hidden": "true" }, text: "←" }),
    el("span", { attrs: { "data-i18n": "backToTasks" } }),
  ]);
  const legacyLink = el("a", {
    className: "ac-btn ac-btn-ghost ac-btn-sm ac-workspace-action",
    id: "consoleWorkspaceLegacyLink",
    attrs: { href: "#", "data-action": "open-legacy-link" },
  }, [
    el("span", { attrs: { "data-i18n": "workspaceOpenLegacy" } }),
  ]);
  const legacyCardsToggle = el("button", {
    className: "ac-btn ac-btn-ghost ac-btn-sm ac-workspace-action",
    id: "consoleLegacyCardsToggle",
    attrs: {
      type: "button",
      "data-wb-action": "toggle-legacy-cards",
      "aria-pressed": "false",
    },
    text: t("wbLegacyCardsShow"),
  });
  const tabs = el("div", {
    className: "ac-tabs",
    id: "consoleWorkspaceTabs",
    attrs: {
      role: "tablist",
      "aria-label": t("workspaceTabsLabel"),
      "data-workspace-tabs": "true",
    },
    hidden: true,
  });
  for (const tab of WORKBENCH_TABS) {
    tabs.append(
      el("button", {
        className: "ac-tab",
        id: `consoleTab-${tab.id}`,
        attrs: {
          type: "button",
          role: "tab",
          "data-tab": tab.id,
          "aria-selected": "false",
          "aria-controls": tab.panelId,
          tabindex: "-1",
          "data-focus-key": `tab:${tab.id}`,
        },
        text: t(tab.labelKey),
      })
    );
  }
  const tabById = Object.fromEntries(WORKBENCH_TABS.map((tab) => [tab.id, tab]));
  const panel = (tabId, children) => {
    const tab = tabById[tabId];
    return el("div", {
      className: "ac-tab-panel",
      id: tab.panelId,
      attrs: {
        role: "tabpanel",
        "aria-labelledby": `consoleTab-${tab.id}`,
        "data-tab-panel": tab.id,
      },
      hidden: true,
    }, [
      el("h2", { className: "ac-tab-heading", id: tab.headingId, attrs: { tabindex: "-1" }, text: t(tab.labelKey) }),
      ...children,
    ]);
  };
  const overviewPanel = panel("overview", [
    el("section", { id: "consoleAcceptanceSummary", className: "ac-wb-section ac-report", hidden: true }),
    // Compatibility target for aria-labelledby / legacy readers; visually
    // hidden because the panel already has its visible tab heading.
    el("span", {
      className: "ac-sr-only",
      id: "consoleWorkbenchOverviewTitle",
      attrs: { "data-i18n": "wbOverviewTitle", hidden: true },
      text: t("wbOverviewTitle"),
    }),
    el("section", {
      className: "ac-wb-section",
      id: "consoleWorkbenchOverview",
      attrs: {
        "data-wb-section": "overview",
        "aria-labelledby": "consoleWorkbenchOverviewTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
  ]);
  const approvalsPanel = panel("approvals", [
    el("section", {
      className: "ac-wb-section",
      id: "consoleApprovals",
      attrs: {
        "data-wb-section": "approvals",
        "aria-labelledby": "consoleApprovalsTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
  ]);
  const evidencePanel = panel("evidence", [
    el("section", {
      id: "consoleAcceptanceReport", className: "ac-wb-section ac-report", hidden: true,
      attrs: { tabindex: "-1", "aria-labelledby": "consoleAcceptanceTitle" },
    }),
    el("div", {
      className: "ac-workspace-panels",
      id: "consoleWorkspacePanels",
      attrs: { "data-workspace-panels": "true" },
      hidden: true,
    }),
    el("section", {
      className: "ac-wb-section",
      id: "consoleActivity",
      attrs: {
        "data-wb-section": "activity",
        "aria-labelledby": "consoleActivityTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
    el("section", {
      className: "ac-wb-section",
      id: "consoleContextAudit",
      attrs: {
        "data-wb-section": "context-audit",
        "aria-labelledby": "consoleContextAuditTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
  ]);
  const goalPanel = panel("goal", [
    el("div", { className: "ac-wb-hold-mount", id: "consoleHoldMount" }),
    el("section", {
      className: "ac-wb-section",
      id: "consoleGoalRevision",
      attrs: {
        "data-wb-section": "goal",
        "aria-labelledby": "consoleGoalRevisionTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
    el("section", {
      className: "ac-wb-section",
      id: "consoleSteer",
      attrs: {
        "data-wb-section": "steer",
        "aria-labelledby": "consoleSteerTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
    el("section", {
      className: "ac-wb-section",
      id: "consoleControls",
      attrs: {
        "data-wb-section": "controls",
        "aria-labelledby": "consoleControlsTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
    el("section", {
      className: "ac-wb-section",
      id: "consoleTakeover",
      attrs: {
        "data-wb-section": "takeover",
        "aria-labelledby": "consoleTakeoverTitle",
        tabindex: "-1",
      },
      hidden: true,
    }),
  ]);
  return el("section", {
    className: "ac-workspace-shell",
    id: "consoleWorkspace",
    attrs: {
      role: "main",
      tabindex: "-1",
      "aria-label": t("workspaceLabelAria"),
      "data-i18n-aria": "workspaceLabelAria",
    },
  }, [
    el("div", { className: "ac-workspace-head" }, [
      el("div", { className: "ac-workspace-top" }, [
        el("div", { className: "ac-workspace-actions" }, [back]),
        el("div", { className: "ac-workspace-titles", id: "consoleWorkspaceDetails" }),
      ]),
    ]),
    tabs,
    overviewPanel,
    approvalsPanel,
    evidencePanel,
    goalPanel,
    // Hidden Stage 3A reader compatibility: the shared header/Overview keep a
    // single visible source of truth, while these data-wb-overview fields stay
    // available under #consoleWorkspace for existing readers.
    el("div", {
      className: "ac-overview-compat",
      id: "consoleOverviewCompat",
      attrs: { hidden: true, "data-overview-compat": "true" },
    }),
  ]);
}

function buildMobileNav() {
  const nav = el("nav", {
    className: "ac-mobile-nav",
    id: "consoleMobileNav",
    attrs: { "aria-label": t("mobileNavLabel"), "data-i18n-aria": "mobileNavLabel" },
  });
  for (const view of MOBILE_NAV_VIEWS) {
    const item = NAV_ITEMS.find((entry) => entry.view === view);
    if (item) nav.append(navButton(item, { mobile: true }));
  }
  return nav;
}

export { viewTitleKey, viewSubtitleKey };

export function createNavigation({
  readView, openNeedsDock, openShortcuts, openPalette, buildStage4Overlays, onRootClick,
  onRootInput, onRootChange, onStage3bToggle, onStage6DisclosureToggle, onRootKeydown,
  bindGlobalEvents, projectManager,
}) {
  function buildTopbar() {
    const state = readView();
    const brand = el("a", {
      className: "ac-topbar-brand",
      id: "consoleTopbarBrand",
      attrs: { href: "#", "data-topbar-action": "brand" },
    }, [
      el("span", { className: "ac-brand-mark", text: "SN" }),
      el("span", { className: "ac-topbar-brand-gap", attrs: { "aria-hidden": "true" }, text: " " }),
      el("span", { className: "ac-topbar-brand-name", text: t("brand") }),
    ]);
    const tasksLink = el("button", {
      className: "ac-topbar-link",
      id: "consoleTopbarTasks",
      attrs: { type: "button", "data-topbar-action": "tasks" },
      text: t("navTasks"),
    });
    const needsCount = el("span", { id: "consoleNeedsCount", attrs: { "data-needs-topbar-count": "true" }, text: "0" });
    const needsLink = el("button", {
      className: "ac-topbar-link",
      id: "consoleTopbarNeeds",
      attrs: { type: "button", "data-topbar-action": "needs" },
    }, [
      el("span", { text: t("navNeedsYou") }),
      el("span", { attrs: { "aria-hidden": "true" }, text: " (" }),
      needsCount,
      el("span", { attrs: { "aria-hidden": "true" }, text: ")" }),
    ]);
    const topbarNav = el("nav", {
      className: "ac-topbar-nav",
      id: "consoleTopbarNav",
      attrs: { "aria-label": t("topbarLabel") },
    }, [tasksLink, needsLink]);
    const projectSwitcher =
      projectManager && typeof projectManager.buildSwitcher === "function"
        ? projectManager.buildSwitcher()
        : null;

    // Hidden compatibility nodes (IDs preserved for old tests/harness; never
    // visible in the Stage 8 default layer). Language/theme live in the profile
    // menu; the Needs pill is replaced by the single topbar "Needs you (N)".
    const langCompat = el("button", {
      id: "consoleLangToggle",
      attrs: { type: "button", hidden: true, "aria-hidden": "true" },
      text: t("languageToggle"),
    });
    const themeCompat = el("button", {
      id: "consoleThemeToggle",
      attrs: { type: "button", hidden: true, "aria-hidden": "true" },
    });
    const pendingCompat = el("button", {
      className: "ac-badge ac-badge-waiting",
      id: "consolePendingIndicator",
      attrs: {
        type: "button",
        hidden: true,
        "aria-hidden": "true",
        "data-stage4-action": "open-needs-dock",
        "aria-haspopup": "dialog",
        "aria-expanded": "false",
      },
      on: { click: (event) => { event.preventDefault(); openNeedsDock(); } },
    });

    const refresh = el("button", {
      className: "ac-icon-button",
      id: "consoleRefresh",
      attrs: {
        type: "button",
        "data-action": "refresh",
        "aria-label": `${t("refresh")} — ${t("refreshAria")}`,
        title: t("refreshHint"),
        "data-i18n-title": "refreshHint",
      },
    }, [
      el("span", { attrs: { "aria-hidden": "true" }, text: "⟳" }),
      el("span", { className: "ac-topbar-label", attrs: { "data-i18n": "refresh" } }),
    ]);
    const newTask = el("button", {
      className: "ac-icon-button ac-primary",
      id: "consoleNewTask",
      attrs: {
        type: "button",
        "data-action": "new-task",
        "aria-label": t("newTask"),
        "data-i18n-aria": "newTask",
        title: t("newTaskLegacyNote"),
        "data-i18n-title": "newTaskLegacyNote",
      },
    }, [
      el("span", { attrs: { "aria-hidden": "true" }, text: "+" }),
      el("span", { className: "ac-topbar-label", attrs: { "data-i18n": "newTask" } }),
    ]);

    // Profile / workspace menu: project switch, language, theme, shortcut help,
    // command palette, Advanced/Developer, legacy console, about. Native
    // <details>; Esc + outside click close and return focus to the summary.
    const menu = el("details", {
      className: "ac-profile-menu",
      id: "consoleProfileMenu",
      attrs: { "data-profile-menu": "true" },
    });
    const summary = el("summary", {
      className: "ac-profile-menu-button",
      id: "consoleProfileMenuButton",
      attrs: {
        "data-focus-key": "profile-menu",
        title: t("menuWorkspace"),
      },
    }, [
      el("span", { className: "ac-profile-avatar", id: "consoleProfileAvatar", attrs: { "aria-hidden": "true" }, text: "?" }),
      el("span", { className: "ac-profile-name", id: "consoleProfileName", text: "" }),
      el("span", { className: "ac-profile-caret", attrs: { "aria-hidden": "true" }, text: "▾" }),
    ]);
    const projectInput = el("input", {
      id: "consoleProject",
      className: "ac-input ac-profile-project-input",
      attrs: {
        type: "text",
        value: state.project,
        autocomplete: "off",
        spellcheck: "false",
        "aria-label": t("projectInputAria"),
        "data-i18n-aria": "projectInputAria",
        title: t("settingsProjectHint"),
        "data-project-input": "true",
      },
    });
    const langButtons = el("div", { className: "ac-segmented ac-profile-segmented", attrs: { role: "group", "aria-label": t("settingsLanguage") } }, [
      el("button", { attrs: { type: "button", "data-lang-choice": "zh", "aria-pressed": locale === "zh" ? "true" : "false" }, text: "中文", dataset: { langChoice: "zh" } }),
      el("button", { attrs: { type: "button", "data-lang-choice": "en", "aria-pressed": locale === "en" ? "true" : "false" }, text: "English", dataset: { langChoice: "en" } }),
    ]);
    const themeButtons = el("div", { className: "ac-segmented ac-profile-segmented", attrs: { role: "group", "aria-label": t("themeLabel") } }, [
      el("button", { attrs: { type: "button", "data-theme-choice": "light", "aria-pressed": state.themePref === "light" ? "true" : "false" }, text: t("themeToggleLight") }),
      el("button", { attrs: { type: "button", "data-theme-choice": "dark", "aria-pressed": state.themePref === "dark" ? "true" : "false" }, text: t("themeToggleDark") }),
      el("button", { attrs: { type: "button", "data-theme-choice": "system", "aria-pressed": state.themePref === "system" ? "true" : "false" }, text: t("themeToggleSystem") }),
    ]);
    const helpItem = el("button", {
      className: "ac-profile-item",
      id: "consoleHelpButton",
      attrs: { type: "button", "aria-haspopup": "dialog" },
      text: t("shortcutsTitle"),
    });
    helpItem.addEventListener("click", (event) => { event.preventDefault(); menu.open = false; openShortcuts(); });
    const commandItem = el("button", {
      className: "ac-profile-item",
      id: "consoleCommandButton",
      attrs: { type: "button", "aria-haspopup": "dialog", "aria-keyshortcuts": "Control+K Meta+K" },
    }, [
      el("span", { text: t("paletteOpenLabel") }),
      el("kbd", { className: "ac-kbd", text: "Ctrl/⌘+K" }),
    ]);
    commandItem.addEventListener("click", (event) => { event.preventDefault(); menu.open = false; openPalette(); });
    const advancedItem = el("button", {
      className: "ac-profile-item",
      id: "consoleMenuAdvanced",
      attrs: { type: "button", "data-topbar-action": "advanced" },
      text: t("navAdvanced"),
    });
    const legacyItem = el("a", {
      className: "ac-profile-item",
      id: "consoleLegacyLink",
      attrs: { href: "#", "data-action": "open-legacy-link", "aria-label": t("legacyLinkAria"), title: t("legacyLinkAria") },
      text: t("workspaceOpenLegacy"),
    });
    const legacyCardsItem = el("button", {
      className: "ac-profile-item",
      id: "consoleLegacyCardsToggle",
      attrs: { type: "button", "data-wb-action": "toggle-legacy-cards", "aria-pressed": "false" },
      text: t("wbLegacyCardsShow"),
    });
    const settingsItem = el("button", {
      className: "ac-profile-item",
      id: "consoleMenuSettings",
      attrs: { type: "button", "data-topbar-action": "settings" },
      text: t("navSettings"),
    });
    const about = el("p", { className: "ac-profile-about", id: "consoleMenuAbout", text: `${t("brand")} · ${t("menuAbout")}` });
    const identity = el("span", {
      className: "ac-topbar-identity ac-profile-identity",
      id: "consoleIdentity",
      attrs: { role: "status", "aria-live": "polite" },
    });
    const menuPanel = el("div", { className: "ac-profile-panel", id: "consoleProfileMenuPanel", attrs: { "data-profile-menu-panel": "true" } }, [
      el("p", { className: "ac-profile-title", text: t("menuWorkspace") }),
      identity,
      el("label", { className: "ac-profile-field", attrs: { for: "consoleProject" } }, [
        el("span", { text: t("projectLabel") }),
        projectInput,
      ]),
      el("div", { className: "ac-profile-group" }, [
        el("span", { className: "ac-profile-group-label", text: t("settingsLanguage") }),
        langButtons,
      ]),
      el("div", { className: "ac-profile-group" }, [
        el("span", { className: "ac-profile-group-label", text: t("settingsTheme") }),
        themeButtons,
      ]),
      el("div", { className: "ac-profile-actions" }, [commandItem, helpItem, settingsItem, advancedItem, legacyCardsItem, legacyItem]),
      about,
    ]);
    menu.append(summary, menuPanel);

    const topbar = el("header", {
      className: "ac-topbar",
      id: "consoleTopbar",
      attrs: { "aria-label": t("topbarLabel"), "data-i18n-aria": "topbarLabel" },
    }, [
      el(
        "div",
        { className: "ac-topbar-left" },
        [brand, projectSwitcher, topbarNav].filter(Boolean)
      ),
      el("div", { className: "ac-topbar-right" }, [
        refresh,
        newTask,
        menu,
        langCompat,
        themeCompat,
        pendingCompat,
      ]),
    ]);
    return topbar;
  }

  function mountShell() {
    const state = readView();
    const root = byId("consoleRoot");
    if (!root) return false;
    clear(root);
    const skip = el("a", {
      className: "ac-skip-link",
      id: "consoleSkipLink",
      attrs: { href: "#consoleMain" },
      text: t("skipToContent"),
    });
    skip.addEventListener("click", (event) => {
      event.preventDefault();
      const target = state.workspace
        ? byId("consoleWorkspaceError") ||
          byId("consoleWorkspaceTitle") ||
          byId("consoleWorkspace")
        : byId("consoleMain");
      if (target && typeof target.focus === "function") {
        target.focus({ preventScroll: true });
      }
    });
    const shell = el("div", { className: "ac-console", id: "consoleShell" }, [
      buildSidebar(),
      buildTopbar(),
      buildMain(),
      buildWorkspaceShell(),
      buildMobileNav(),
    ]);
    const stage4Nodes = buildStage4Overlays();
    const offlineBanner = stage4Nodes.shift();
    // The offline banner sits in normal flow above the shell (non-interactive),
    // so it never covers or intercepts the topbar at any width/zoom.
    root.append(skip, offlineBanner, shell, ...stage4Nodes);
    applyTranslations(root);
    root.addEventListener("click", onRootClick);
    root.addEventListener("input", onRootInput);
    root.addEventListener("change", onRootChange);
    root.addEventListener("toggle", onStage3bToggle, true);
    root.addEventListener("toggle", onStage6DisclosureToggle, true);
    root.addEventListener("keydown", onRootKeydown);
    bindGlobalEvents();
    return true;
  }

  return { buildTopbar, mountShell };
}
