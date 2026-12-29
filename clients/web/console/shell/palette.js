import {
  PALETTE_ACTIONS, PALETTE_NAV, WORKBENCH_PALETTE_SECTIONS, buildPaletteModel,
  PALETTE_EXPANDED_MAX_RESULTS, applyPaletteFrozenOrder, PALETTE_QUICK_MAX, PALETTE_TABS,
} from "../core/control.js";
import { el, byId } from "../core/dom.js";
import { issueOriginOf, remainingText } from "../core/format.js";
import { approvalKindLabelKey, singleLine as wbSingleLine } from "../core/workbench.js";
import { wbPhaseText } from "../panels/common.js";
import { t } from "./language.js";

function paletteActionDefs() {
  return PALETTE_ACTIONS.map((def) => ({ ...def, label: t(def.labelKey) }));
}

function paletteNavDefs() {
  return PALETTE_NAV.map((def) => ({ ...def, label: t(def.labelKey) }));
}

function paletteSectionDefs() {
  return WORKBENCH_PALETTE_SECTIONS.map((def) => ({
    ...def,
    label: t(def.labelKey),
    subtitle: def.kind === "tab" ? t("workspaceTabsLabel") : t("paletteSectionHint"),
    headingId: def.kind === "tab" ? `consoleTabHeading-${def.target}` : "",
  }));
}

function paletteItemNode(item, active) {
  const attrs = {
    id: item.resultId,
    role: "option",
    "data-palette-item": "true",
    "data-group": item.group,
    "data-kind": item.kind,
    "data-id": item.idValue || item.id,
    "data-active": active ? "true" : "false",
    "aria-selected": active ? "true" : "false",
    tabindex: "-1",
  };
  if (item.kind === "task") {
    attrs["data-task-id"] = item.taskId;
    if (item.clientTaskId) attrs["data-client-task-id"] = item.clientTaskId;
  } else if (item.kind === "needs") {
    attrs["data-task-id"] = item.taskId;
    attrs["data-approval-id"] = item.approvalId || "";
    attrs["data-approval-kind"] = item.approvalKind || "";
  } else if (item.kind === "section" || item.kind === "tab") {
    attrs["data-section-target"] = item.sectionTarget || item.tabTarget || item.idValue;
    if (item.tabTarget) attrs["data-tab-target"] = item.tabTarget;
  } else if (item.kind === "action") {
    attrs["data-palette-action"] = item.action;
  } else if (item.kind === "nav") {
    attrs["data-palette-nav"] = item.view;
  }
  if (item.quick) {
    attrs["data-palette-quick"] = String(item.quick);
    attrs["aria-keyshortcuts"] = `Control+${item.quick} Meta+${item.quick}`;
  }
  const main = el("span", { className: "ac-palette-item-main" }, [
    el("span", { className: "ac-palette-item-label", text: item.label }),
    item.subtitle ? el("span", { className: "ac-palette-item-sub", text: item.subtitle }) : null,
  ]);
  const kindTag =
    item.kind === "action"
      ? t("paletteGroupActions")
      : item.kind === "nav"
        ? t("paletteGroupNavigation")
        : item.kind === "section"
          ? t("wbNavLabel")
          : item.kind === "tab"
            ? t("workspaceTabsLabel")
            : item.kind === "task"
            ? t("paletteGroupTasks")
            : t("wbApprovalsTitle");
  return el("div", { className: "ac-palette-item", attrs }, [
    main,
    item.quick
      ? el("kbd", {
          className: "ac-palette-quick",
          attrs: { "data-palette-quick-badge": String(item.quick), "aria-hidden": "true", title: t("paletteQuickTitle", { number: String(item.quick) }) },
          text: String(item.quick),
        })
      : null,
    el("span", { className: "ac-palette-item-kind", text: kindTag }),
  ].filter(Boolean));
}

export function createPalette({
  readView, resolveRowTitle, scenarioLabelFor, needsTitleTask, workbenchTask, stage4State,
  enterCreate, closeStage4Overlays, clearShortcutPrefix, setOverlayOpenClass,
  overlayController, manualRefresh, toggleTheme, toggleLanguage, bridge, openShortcuts,
  switchView, setWorkspaceTab, focusWorkbenchSection, openWorkspace,
}) {
  /* ----------------------------------------------------------- Command palette */

  function paletteTaskEntries() {
    const state = readView();
    const tasks = Array.isArray(state.tasks) ? state.tasks : [];
    return tasks.map((task) => {
      let title = "";
      try {
        title = resolveRowTitle(task).title || task.taskId;
      } catch {
        title = task.taskName || task.taskId || "";
      }
      let phase = "";
      try {
        phase = wbPhaseText(task.phase);
      } catch {
        phase = String(task.phase || "");
      }
      let scenario = "";
      try {
        scenario = scenarioLabelFor(task) || "";
      } catch {
        scenario = "";
      }
      let issue = "";
      try {
        const origin = issueOriginOf(task.issueOrigin);
        issue = origin ? origin.title || `${origin.repo}#${origin.numberText}` : "";
      } catch {
        issue = "";
      }
      return {
        ...task,
        paletteTitle: title,
        palettePhase: phase,
        paletteScenario: scenario,
        paletteIssue: issue,
      };
    });
  }

  function paletteNeedsRows() {
    const state = readView();
    return (Array.isArray(state.needsRows) ? state.needsRows : []).map((row) => {
      let title = row.taskId || "";
      try {
        title = resolveRowTitle(needsTitleTask(row), row.taskId).title || row.taskId;
      } catch {
        title = row.taskId || "";
      }
      const kindKey = approvalKindLabelKey(row.kind);
      const kindLabel = kindKey ? t(kindKey) : wbSingleLine(row.kind || "—", 32);
      let remaining = "";
      try {
        remaining = remainingText(row, t) || "";
      } catch {
        remaining = "";
      }
      return {
        ...row,
        paletteTitle: title,
        paletteKindLabel: kindLabel,
        paletteRemaining: remaining,
      };
    });
  }

  function workspaceWorkbenchValid() {
    const state = readView();
    return Boolean(
      workbenchTask() &&
        state.workspace &&
        !state.workspace.invalid &&
        !state.workspace.error &&
        !state.createMode
    );
  }

  function buildCurrentPaletteModel() {
    const s4 = stage4State();
    const expanded = s4.palette.expanded === true;
    return buildPaletteModel({
      query: s4.palette.query,
      tasks: paletteTaskEntries(),
      needsRows: paletteNeedsRows(),
      hasWorkspace: workspaceWorkbenchValid(),
      tab: s4.palette.tab || "all",
      actionDefs: paletteActionDefs(),
      navDefs: paletteNavDefs(),
      sectionDefs: paletteSectionDefs(),
      ...(expanded
        ? {
            maxResults: PALETTE_EXPANDED_MAX_RESULTS,
            maxTasks: PALETTE_EXPANDED_MAX_RESULTS,
            maxNeeds: PALETTE_EXPANDED_MAX_RESULTS,
            maxActions: 12,
            maxNav: 12,
            maxSections: 20,
          }
        : {}),
    });
  }

  function applyPaletteActive() {
    const s4 = stage4State();
    const model = s4.palette.model;
    const input = byId("consolePaletteInput");
    if (!model || !model.items.length) {
      if (input) input.removeAttribute("aria-activedescendant");
      return;
    }
    const index = Math.max(0, Math.min(model.items.length - 1, s4.palette.activeIndex));
    s4.palette.activeIndex = index;
    const active = model.items[index];
    for (const node of document.querySelectorAll("#consolePaletteResults [data-palette-item]")) {
      const isActive = node.id === active.resultId;
      node.dataset.active = isActive ? "true" : "false";
      node.setAttribute("aria-selected", isActive ? "true" : "false");
      if (isActive) {
        try {
          node.scrollIntoView({ block: "nearest" });
        } catch {
          // Ignore.
        }
      }
    }
    if (input) {
      input.setAttribute("aria-activedescendant", active.resultId);
      input.dataset.activeKind = active.kind;
    }
  }

  function paletteDataSignature() {
    const state = readView();
    const taskPart = (Array.isArray(state.tasks) ? state.tasks : [])
      .map((task) => `${task.taskId}:${task.rev}:${task.clientTaskId || ""}`)
      .join(",");
    const needsPart = (Array.isArray(state.needsRows) ? state.needsRows : [])
      .map((row) => `${row.taskId}:${row.approvalId || ""}:${row.state || ""}:${row.remainingSeconds ?? ""}`)
      .join(",");
    return `${state.tasks.length}|${state.needsRows.length}|${taskPart}|${needsPart}`;
  }

  function renderPaletteResults({ keepActive = true } = {}) {
    const s4 = stage4State();
    const results = byId("consolePaletteResults");
    const note = byId("consolePaletteNote");
    const input = byId("consolePaletteInput");
    if (!results) return;
    const previous = s4.palette.model;
    const previousActive =
      keepActive && previous && previous.items[s4.palette.activeIndex]
        ? previous.items[s4.palette.activeIndex].id
        : "";
    let model = buildCurrentPaletteModel();
    // Stage 16: freeze empty-query order at open; a later loaded-data refresh may
    // append new items but never reshuffles the numbered targets.
    if (!String(s4.palette.query || "").trim() && (s4.palette.tab || "all") === "all" && Array.isArray(s4.palette.frozenIds) && s4.palette.frozenIds.length) {
      model = applyPaletteFrozenOrder(model, s4.palette.frozenIds);
    }
    s4.palette.model = model;
    for (let qi = 0; qi < model.items.length; qi += 1) {
      if (qi < PALETTE_QUICK_MAX) model.items[qi].quick = qi + 1;
      else delete model.items[qi].quick;
    }
    if (previousActive) {
      const index = model.items.findIndex((item) => item.id === previousActive);
      if (index >= 0) s4.palette.activeIndex = index;
      else s4.palette.activeIndex = Math.max(0, Math.min(model.items.length - 1, s4.palette.activeIndex));
    }
    s4.palette.dataSig = paletteDataSignature();
    if (note) {
      note.textContent = t("paletteNote", { count: model.loadedCount });
      note.dataset.loadedCount = String(model.loadedCount);
      note.dataset.loadedOnly = "true";
    }
    if (input) input.value = s4.palette.query;
    results.replaceChildren();
    // An empty listbox with no option children is an ARIA violation
    // (aria-required-children); only expose role=listbox when options exist.
    if (model.empty) {
      results.removeAttribute("role");
      results.removeAttribute("aria-label");
    } else {
      results.setAttribute("role", "listbox");
      results.setAttribute("aria-label", t("paletteTitle"));
    }
    let ordinal = 0;
    for (const group of model.groups) {
      const header = el("div", {
        className: "ac-palette-group-head",
        attrs: { "data-palette-group": group.id, "data-palette-group-head": group.id, role: "presentation" },
        text: t(group.labelKey),
      });
      results.append(header);
      for (const item of group.items) {
        const active = ordinal === s4.palette.activeIndex;
        ordinal += 1;
        results.append(paletteItemNode(item, active));
      }
    }
    if (model.empty) {
      results.append(
        el("p", {
          className: "ac-wb-empty",
          id: "consolePaletteEmpty",
          attrs: { role: "status" },
          text: t("paletteEmpty", { query: wbSingleLine(s4.palette.query, 80) || "…" }),
        }),
        el("div", { className: "ac-palette-fallback", attrs: { "data-palette-fallback": "new-task" } }, [
          el("button", {
            className: "ac-btn ac-btn-secondary ac-btn-sm",
            id: "consolePaletteNewTaskFallback",
            attrs: { type: "button", "data-palette-fallback": "new-task", "data-focus-key": "palette-new-task-fallback" },
            text: t("paletteNewTaskFallback"),
            on: { click: (event) => { event.preventDefault(); closePalette({ restoreFocus: false }); enterCreate(); } },
          }),
        ])
      );
    }
    const limitedNode = byId("consolePaletteLimited");
    if (limitedNode) {
      limitedNode.hidden = !model.limited;
      limitedNode.textContent = model.limited
        ? t("paletteLimited", { shown: String(model.shown ?? model.items.length) })
        : "";
    }
    const seeMore = byId("consolePaletteSeeMore");
    if (seeMore) {
      const canSeeMore = Boolean(model.limited || s4.palette.expanded === true);
      seeMore.hidden = !canSeeMore;
      seeMore.textContent = s4.palette.expanded === true ? t("paletteSeeFewer") : t("paletteSeeMore");
      seeMore.setAttribute("aria-expanded", s4.palette.expanded === true ? "true" : "false");
    }
    updatePaletteTabs();
    if (!model.items.length) s4.palette.activeIndex = 0;
    applyPaletteActive();
  }

  function updatePaletteTabs() {
    const s4 = stage4State();
    const current = s4.palette.tab || "all";
    for (const button of document.querySelectorAll("#consolePaletteTabs [data-palette-tab]")) {
      const active = button.getAttribute("data-palette-tab") === current;
      button.setAttribute("aria-selected", active ? "true" : "false");
      button.setAttribute("tabindex", active ? "0" : "-1");
    }
  }

  function setPaletteTab(tab) {
    const s4 = stage4State();
    const wanted = PALETTE_TABS.some((item) => item.id === tab) ? tab : "all";
    s4.palette.tab = wanted;
    s4.palette.activeIndex = 0;
    s4.palette.expanded = false;
    renderPaletteResults({ keepActive: false });
  }

  function renderPaletteShell() {
    const panel = byId("consolePalettePanel");
    const s4 = stage4State();
    if (!panel) return;
    panel.replaceChildren();
    const close = el("button", {
      className: "ac-icon-button ac-overlay-close",
      id: "consolePaletteClose",
      attrs: { type: "button", "aria-label": t("shortcutsClose") },
      text: "✕",
      on: { click: (event) => { event.preventDefault(); closePalette(); } },
    });
    panel.append(
      el("div", { className: "ac-overlay-head" }, [
        el("h2", { className: "ac-overlay-title", id: "consolePaletteTitle", text: t("paletteTitle") }),
        close,
      ])
    );
    const input = el("input", {
      className: "ac-palette-input",
      id: "consolePaletteInput",
      attrs: {
        type: "text",
        role: "combobox",
        autocomplete: "off",
        spellcheck: "false",
        "aria-controls": "consolePaletteResults",
        "aria-expanded": "true",
        "aria-autocomplete": "list",
        "aria-label": t("paletteInputLabel"),
        placeholder: t("palettePlaceholder"),
        "data-focus-key": "palette-input",
      },
      on: {
        input: (event) => {
          s4.palette.query = String(event.target.value || "");
          s4.palette.activeIndex = 0;
          s4.palette.expanded = false;
          renderPaletteResults();
        },
      },
    });
    // Stage 16: filter tabs (All + Actions/Tasks/Needs/Tabs) + loaded-only note.
    const paletteTabs = el("div", {
      className: "ac-palette-tabs",
      id: "consolePaletteTabs",
      attrs: { role: "tablist", "aria-label": t("paletteTabsLabel") },
    });
    for (const tab of PALETTE_TABS) {
      paletteTabs.append(
        el("button", {
          className: "ac-palette-tab",
          id: `consolePaletteTab-${tab.id}`,
          attrs: {
            type: "button",
            role: "tab",
            "data-palette-tab": tab.id,
            "aria-controls": "consolePaletteResults",
            "aria-selected": (s4.palette.tab || "all") === tab.id ? "true" : "false",
            tabindex: (s4.palette.tab || "all") === tab.id ? "0" : "-1",
          },
          text: t(tab.labelKey),
          on: { click: (event) => { event.preventDefault(); setPaletteTab(tab.id); } },
        })
      );
    }
    paletteTabs.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      const ids = PALETTE_TABS.map((item) => item.id);
      const active = document.activeElement && document.activeElement.getAttribute ? document.activeElement.getAttribute("data-palette-tab") : "";
      let idx = Math.max(0, ids.indexOf(active || stage4State().palette.tab || "all"));
      if (event.key === "ArrowLeft") idx = (idx - 1 + ids.length) % ids.length;
      else if (event.key === "ArrowRight") idx = (idx + 1) % ids.length;
      else if (event.key === "Home") idx = 0;
      else idx = ids.length - 1;
      event.preventDefault();
      event.stopPropagation();
      setPaletteTab(ids[idx]);
      const next = byId(`consolePaletteTab-${ids[idx]}`);
      if (next && typeof next.focus === "function") next.focus({ preventScroll: true });
    });
    const note = el("p", { className: "ac-wb-hint", id: "consolePaletteNote", attrs: { "data-loaded-count": "0", "data-loaded-only": "true" } });
    const limited = el("p", { className: "ac-wb-hint", id: "consolePaletteLimited", hidden: true });
    const seeMore = el("button", {
      className: "ac-btn ac-btn-secondary ac-btn-sm",
      id: "consolePaletteSeeMore",
      attrs: { type: "button", "data-palette-see-more": "true", "aria-controls": "consolePaletteResults", "aria-expanded": "false", hidden: true },
      text: t("paletteSeeMore"),
      on: {
        click: (event) => {
          event.preventDefault();
          s4.palette.expanded = !s4.palette.expanded;
          s4.palette.activeIndex = 0;
          renderPaletteResults({ keepActive: false });
        },
      },
    });
    const results = el("div", { className: "ac-palette-results", id: "consolePaletteResults", attrs: { role: "listbox", "aria-label": t("paletteTitle") } });
    results.addEventListener("click", (event) => {
      const itemNode = event.target.closest ? event.target.closest("[data-palette-item]") : null;
      if (!itemNode) return;
      event.preventDefault();
      const model = stage4State().palette.model;
      const item = model && model.items.find((entry) => entry.resultId === itemNode.id);
      if (item) selectPaletteItem(item);
    });
    panel.append(input, paletteTabs, note, limited, seeMore, results);
  }

  function openPalette() {
    const s4 = stage4State();
    if (s4.palette.open) return;
    closeStage4Overlays({ restoreFocus: false });
    s4.palette.returnFocus = document.activeElement || byId("consoleProfileMenuButton");
    s4.palette.open = true;
    s4.palette.query = "";
    s4.palette.activeIndex = 0;
    s4.palette.tab = "all";
    s4.palette.expanded = false;
    // Stage 16: snapshot the empty-query order at open; numeric 1–6 targets and
    // the list order remain stable through background refreshes while open.
    try {
      s4.palette.frozenIds = buildCurrentPaletteModel().items.map((item) => item.id);
    } catch {
      s4.palette.frozenIds = [];
    }
    clearShortcutPrefix();
    renderPaletteShell();
    setOverlayOpenClass();
    renderPaletteResults();
    overlayController().open("palette", {
      opener: s4.palette.returnFocus,
      fallbackFocus: "consoleProfileMenuButton",
      focusTarget: () => byId("consolePaletteInput"),
    });
  }

  function closePalette({ restoreFocus = true } = {}) {
    const s4 = stage4State();
    if (!s4.palette.open) return;
    s4.palette.open = false;
    overlayController().close("palette", { restoreFocus: Boolean(restoreFocus) });
    setOverlayOpenClass();
    s4.palette.returnFocus = null;
  }

  function runPaletteAction(item) {
    if (!item) return;
    if (item.kind === "action") {
      const action = item.action;
      if (action === "new-task") enterCreate();
      else if (action === "refresh") manualRefresh();
      else if (action === "toggle-theme") toggleTheme();
      else if (action === "toggle-language") toggleLanguage();
      else if (action === "open-legacy") {
        try {
          const url = bridge && bridge.legacyUrl ? bridge.legacyUrl() : "/?legacy=1";
          globalThis.location.assign(url);
        } catch {
          // Ignore in non-browser environments.
        }
      } else if (action === "help") openShortcuts();
      return;
    }
    if (item.kind === "nav") {
      switchView(item.view);
      return;
    }
    if (item.kind === "tab") {
      setWorkspaceTab(item.tabTarget || item.idValue, { focusHeading: true, updateUrl: true, userInitiated: true });
      return;
    }
    if (item.kind === "section") {
      focusWorkbenchSection(item.sectionTarget);
      return;
    }
    if (item.kind === "task") {
      openWorkspace({ taskId: item.taskId, deepLink: false });
      return;
    }
    if (item.kind === "needs") {
      openWorkspace({ taskId: item.taskId, approvalId: item.approvalId || "", deepLink: false });
    }
  }

  function selectPaletteItem(item) {
    if (!item) return;
    closePalette({ restoreFocus: false });
    runPaletteAction(item);
  }

  function movePaletteActive(direction) {
    const s4 = stage4State();
    const model = s4.palette.model;
    if (!model || !model.items.length) return;
    let index = s4.palette.activeIndex;
    if (direction === "home") index = 0;
    else if (direction === "end") index = model.items.length - 1;
    else index = Math.max(0, Math.min(model.items.length - 1, index + (direction === "up" ? -1 : 1)));
    s4.palette.activeIndex = index;
    applyPaletteActive();
  }

  return {
    openPalette, paletteDataSignature, renderPaletteResults, closePalette,
    selectPaletteItem, movePaletteActive,
  };
}
