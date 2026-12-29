import { SHORTCUT_ROWS, SHORTCUT_SEQUENCE_TIMEOUT_MS, shortcutSequenceStep } from "../core/control.js";
import { byId, el } from "../core/dom.js";
import { safeDeepLinkId, cleanText, remainingText } from "../core/format.js";
import { normalizeSelection } from "../core/review.js";
import { approvalKindLabelKey, singleLine as wbSingleLine } from "../core/workbench.js";
import { wbFocusNode } from "../panels/common.js";
import { reviewIsNarrow } from "../review/context.js";
import { makeBadge, safeErrorText, isEditableTarget } from "./dom.js";
import { t } from "./language.js";

export function createShortcuts({
  stage4State, closeStage4Overlays, setOverlayOpenClass, overlayController,
  needsTitleTask, resolveRowTitle, readView, manualRefresh, switchView, closePalette,
  openPalette, reviewCanUseShortcut, navigateReviewChange, selectPaletteItem,
  currentWorkspaceTab, reviewUiState, cancelReviewComposer, rerenderReviewView,
  movePaletteActive, enterCreate, openReviewCommentForShortcut,
}) {
  /* ------------------------------------------------------------ Needs-you dock */

  function openNeedsDock() {
    const s4 = stage4State();
    if (s4.dock.open) {
      closeNeedsDock();
      return;
    }
    closeStage4Overlays({ restoreFocus: false });
    s4.dock.returnFocus = document.activeElement || byId("consoleOpenNeedsDock") || byId("consoleTopbarNeeds");
    s4.dock.open = true;
    clearShortcutPrefix();
    renderNeedsDock();
    setOverlayOpenClass();
    updatePendingIndicatorExpanded();
    overlayController().open("dock", {
      opener: s4.dock.returnFocus,
      fallbackFocus: "consoleTopbarNeeds",
      focusTarget: () => byId("consoleNeedsDockClose"),
    });
  }

  function closeNeedsDock({ restoreFocus = true } = {}) {
    const s4 = stage4State();
    if (!s4.dock.open) return;
    s4.dock.open = false;
    overlayController().close("dock", { restoreFocus: Boolean(restoreFocus) });
    setOverlayOpenClass();
    updatePendingIndicatorExpanded();
    s4.dock.returnFocus = null;
  }

  function updatePendingIndicatorExpanded() {
    const indicator = byId("consolePendingIndicator");
    if (indicator) indicator.setAttribute("aria-expanded", stage4State().dock.open ? "true" : "false");
  }

  function needsDockRowNode(row) {
    const task = needsTitleTask(row);
    const title = resolveRowTitle(task, row.taskId).title || row.taskId;
    const taskId = safeDeepLinkId(row.taskId) || cleanText(row.taskId, 128);
    const approvalId = safeDeepLinkId(row.approvalId) || cleanText(row.approvalId, 128);
    const kindKey = approvalKindLabelKey(row.kind);
    const kindLabel = kindKey ? t(kindKey) : wbSingleLine(row.kind || "—", 32);
    let remaining = "";
    try {
      remaining = remainingText(row, t) || "";
    } catch {
      remaining = "";
    }
    const active = document.activeElement;
    const activeRow = active && active.closest ? active.closest("[data-needs-dock-row]") : null;
    const activeKey = activeRow
      ? `${activeRow.getAttribute("data-task-id")}:${activeRow.getAttribute("data-approval-id")}`
      : "";
    const focusReview = Boolean(
      active && active.getAttribute && active.getAttribute("data-needs-dock-review") === "true"
    );
    const rowEl = el("li", {
      className: "ac-needs-dock-row",
      attrs: {
        "data-needs-dock-row": "true",
        "data-task-id": taskId,
        "data-approval-id": approvalId,
        "data-kind": String(row.kind || ""),
        "data-state": String(row.state || ""),
        "data-remaining-seconds": String(row.remainingSeconds ?? ""),
      },
    }, [
      el("div", { className: "ac-needs-dock-row-main" }, [
        el("strong", { text: title }),
        el("div", { className: "ac-row-badges" }, [
          makeBadge(kindLabel, "waiting"),
          remaining ? makeBadge(remaining, "idle") : null,
          row.makerCheckerRequired === true ? makeBadge(t("needsDockMakerChecker"), "idle") : null,
        ].filter(Boolean)),
        el("small", { className: "ac-needs-dock-meta", text: [t("needsDockTask", { taskId }), approvalId, row.creator ? t("needsDockCreator", { creator: cleanText(row.creator, 64) }) : ""].filter(Boolean).join(" · ") }),
      ]),
      el("div", { className: "ac-row-actions" }, [
        el("button", {
          className: "ac-button ac-primary",
          attrs: {
            type: "button",
            "data-action": "review",
            "data-task-id": taskId,
            "data-approval-id": approvalId,
            "data-needs-dock-review": "true",
            "data-focus-key": `needs-dock-review:${taskId}:${approvalId}`,
          },
          text: t("needsDockReview"),
        }),
      ]),
    ]);
    if (activeKey === `${taskId}:${approvalId}`) rowEl.dataset.wasFocused = "true";
    if (focusReview) rowEl.dataset.wasReviewFocused = "true";
    return rowEl;
  }

  function renderNeedsDock() {
    const state = readView();
    const panel = byId("consoleNeedsDockPanel");
    const s4 = stage4State();
    if (!panel) return;
    let focusSelector = "";
    const active = document.activeElement;
    if (active && panel.contains(active)) {
      if (active.closest && active.closest("[data-needs-dock-row]")) {
        const row = active.closest("[data-needs-dock-row]");
        const base = `${row.getAttribute("data-task-id")}:${row.getAttribute("data-approval-id")}`;
        focusSelector = active.getAttribute("data-needs-dock-review") === "true"
          ? `[data-needs-dock-row][data-task-id="${CSS.escape(row.getAttribute("data-task-id"))}"][data-approval-id="${CSS.escape(row.getAttribute("data-approval-id"))}"] [data-needs-dock-review]`
          : "";
      } else if (active.id) {
        focusSelector = `#${active.id}`;
      }
    }
    const rows = Array.isArray(state.needsRows) ? state.needsRows : [];
    const loading = Boolean(state.loadingOverview && !state.overview.data && !rows.length);
    const error = state.overview && state.overview.error && !rows.length ? String(state.overview.error) : "";
    const children = [];
    children.push(
      el("div", { className: "ac-overlay-head" }, [
        el("h2", { className: "ac-overlay-title", id: "consoleNeedsDockTitle", text: t("needsDockTitle") }),
        el("button", {
          className: "ac-icon-button ac-overlay-close",
          id: "consoleNeedsDockClose",
          attrs: { type: "button", "aria-label": t("needsDockClose") },
          text: "✕",
          on: { click: (event) => { event.preventDefault(); closeNeedsDock(); } },
        }),
      ]),
      el("p", { className: "ac-wb-hint", id: "consoleNeedsDockNote", text: t("needsDockNote") })
    );
    if (loading) {
      children.push(el("p", { className: "ac-wb-empty", id: "consoleNeedsDockLoading", attrs: { role: "status" }, text: t("needsDockLoading") }));
    } else if (error) {
      children.push(
        el("div", { className: "ac-wb-alert", id: "consoleNeedsDockError", attrs: { role: "alert", "data-tone": "warning" } }, [
          el("span", { text: t("needsDockError", { message: safeErrorText(error) }) }),
          el("button", {
            className: "ac-button",
            id: "consoleNeedsDockRetry",
            attrs: { type: "button", "data-stage4-action": "needs-retry" },
            text: t("needsDockRetry"),
            on: { click: (event) => { event.preventDefault(); manualRefresh(); } },
          }),
        ])
      );
    } else if (!rows.length) {
      children.push(el("p", { className: "ac-wb-empty", id: "consoleNeedsDockEmpty", text: t("needsDockEmpty") }));
    } else {
      const list = el("ul", { className: "ac-needs-dock-list", id: "consoleNeedsDockList", attrs: { "aria-label": t("needsDockTitle") } });
      for (const row of rows) list.append(needsDockRowNode(row));
      children.push(list);
    }
    children.push(
      el("div", { className: "ac-overlay-actions" }, [
        el("button", {
          className: "ac-button",
          id: "consoleNeedsDockViewAll",
          attrs: { type: "button", "data-stage4-action": "needs-view-all" },
          text: t("needsDockViewAll"),
          on: {
            click: (event) => {
              event.preventDefault();
              closeNeedsDock({ restoreFocus: false });
              switchView("needs");
            },
          },
        }),
      ])
    );
    panel.replaceChildren(...children);
    if (focusSelector) {
      try {
        const target = panel.querySelector(focusSelector);
        if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
      } catch {
        // Focus preservation is best-effort.
      }
    }
  }

  /* --------------------------------------------------------------- Shortcuts */

  function openShortcuts() {
    const s4 = stage4State();
    if (s4.shortcuts.open) return;
    closeStage4Overlays({ restoreFocus: false });
    s4.shortcuts.returnFocus = document.activeElement || byId("consoleProfileMenuButton");
    s4.shortcuts.open = true;
    clearShortcutPrefix();
    renderShortcuts();
    setOverlayOpenClass();
    overlayController().open("shortcuts", {
      opener: s4.shortcuts.returnFocus,
      fallbackFocus: "consoleProfileMenuButton",
      focusTarget: () => byId("consoleShortcutsClose"),
    });
  }

  function closeShortcuts({ restoreFocus = true } = {}) {
    const s4 = stage4State();
    if (!s4.shortcuts.open) return;
    s4.shortcuts.open = false;
    overlayController().close("shortcuts", { restoreFocus: Boolean(restoreFocus) });
    setOverlayOpenClass();
    s4.shortcuts.returnFocus = null;
  }

  function renderShortcuts() {
    const panel = byId("consoleShortcutsPanel");
    if (!panel) return;
    const groups = [
      { id: "global", titleKey: "shortcutsGroupGlobal", rows: SHORTCUT_ROWS.filter((row) => row.group === "global") },
      { id: "navigation", titleKey: "shortcutsGroupNavigation", rows: SHORTCUT_ROWS.filter((row) => row.group === "navigation") },
      { id: "workspace", titleKey: "shortcutsGroupWorkspace", rows: [] },
    ];
    const children = [
      el("div", { className: "ac-overlay-head" }, [
        el("h2", { className: "ac-overlay-title", id: "consoleShortcutsTitle", text: t("shortcutsTitle") }),
        el("button", {
          className: "ac-icon-button ac-overlay-close",
          id: "consoleShortcutsClose",
          attrs: { type: "button", "aria-label": t("shortcutsClose") },
          text: "✕",
          on: { click: (event) => { event.preventDefault(); closeShortcuts(); } },
        }),
      ]),
      el("p", { className: "ac-wb-hint", id: "consoleShortcutsIntro", text: t("shortcutsIntro") }),
      el("p", { className: "ac-wb-hint", id: "consoleShortcutsTimeout", text: t("shortcutsTimeoutHint") }),
    ];
    const groupsBox = el("div", { id: "consoleShortcutsList", attrs: { "data-shortcuts-list": "true" } });
    for (const group of groups) {
      const box = el("section", { className: "ac-shortcuts-group", attrs: { "data-shortcuts-group": group.id } });
      box.append(el("h3", { text: t(group.titleKey) }));
      const list = el("ul", { className: "ac-shortcuts-list" });
      for (const row of group.rows) {
        list.append(
          el("li", {
            className: "ac-shortcuts-row",
            attrs: { "data-shortcut-row": "true", "data-keys": row.keys, "data-action": row.action },
          }, [
            el("kbd", { className: "ac-kbd", text: row.keys }),
            el("span", { text: t(row.labelKey) }),
          ])
        );
      }
      box.append(list);
      groupsBox.append(box);
    }
    // Workspace section navigation row (not bound to a single key).
    groupsBox.append(
      el("section", { className: "ac-shortcuts-group", attrs: { "data-shortcuts-group": "workspace" } }, [
        el("h3", { text: t("shortcutsGroupWorkspace") }),
        el("ul", { className: "ac-shortcuts-list" }, [
          el("li", { className: "ac-shortcuts-row", attrs: { "data-shortcut-row": "true", "data-keys": "Tab", "data-action": "section-nav" } }, [
            el("kbd", { className: "ac-kbd", text: "Tab" }),
            el("span", { text: t("shortcutSectionNav") }),
          ]),
        ]),
      ])
    );
    children.push(groupsBox);
    panel.replaceChildren(...children);
  }

  /* ------------------------------------------------------ Shortcut keyboard */

  function clearShortcutPrefix() {
    const s4 = stage4State();
    s4.shortcutPrefix = "";
    s4.shortcutLastAt = 0;
    if (s4.shortcutHintTimer) {
      clearTimeout(s4.shortcutHintTimer);
      s4.shortcutHintTimer = null;
    }
    const hint = byId("consoleShortcutHint");
    if (hint) {
      hint.hidden = true;
      hint.textContent = "";
    }
  }

  function showShortcutHint() {
    const s4 = stage4State();
    const hint = byId("consoleShortcutHint");
    if (!hint) return;
    hint.textContent = t("shortcutHintG");
    hint.hidden = false;
    if (s4.shortcutHintTimer) clearTimeout(s4.shortcutHintTimer);
    s4.shortcutHintTimer = setTimeout(() => {
      s4.shortcutHintTimer = null;
      clearShortcutPrefix();
    }, SHORTCUT_SEQUENCE_TIMEOUT_MS + 40);
  }

  function onStage4Keydown(event) {
    const target = event.target;
    const composing = event.isComposing === true || event.keyCode === 229;
    const key = typeof event.key === "string" ? event.key : "";
    const s4 = stage4State();
    const ctrl = overlayController();
    const activeOverlay = ctrl.getActive();
    const paletteOpen = activeOverlay === "palette" || s4.palette.open;
    const shortcutsOpen = activeOverlay === "shortcuts" || s4.shortcuts.open;
    const dockOpen = activeOverlay === "dock" || s4.dock.open;
    const confirmOpen = activeOverlay === "confirm";

    // Ctrl/⌘+K toggles the palette (even while typing, except during IME).
    if (!composing && (event.ctrlKey || event.metaKey) && !event.altKey && key.toLowerCase() === "k") {
      event.preventDefault();
      event.stopPropagation();
      if (confirmOpen) return; // an in-flight confirm blocks switching dialogs
      if (activeOverlay === "palette") closePalette();
      else openPalette();
      return;
    }
    if (composing) return;

    // Stage 8: Esc closes the profile/workspace menu and returns focus to its trigger.
    if (key === "Escape") {
      const profileMenu = byId("consoleProfileMenu");
      if (profileMenu && profileMenu.open && !activeOverlay) {
        profileMenu.open = false;
        event.preventDefault();
        event.stopPropagation();
        wbFocusNode("consoleProfileMenuButton");
        return;
      }
    }

    // Stage 7A: F7 / Shift+F7 step through diff changes while the preview is open.
    if (key === "F7" && !event.ctrlKey && !event.metaKey && !event.altKey) {
      if (reviewCanUseShortcut()) {
        event.preventDefault();
        event.stopPropagation();
        navigateReviewChange(event.shiftKey ? -1 : 1);
      }
      return;
    }

    // Stage 16: Ctrl/⌘+1–6 jump to the numbered visible palette item (only when
    // that loaded/available item exists; never invents an action).
    if (paletteOpen && (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
      const digitMatch = /^([1-6])$/.exec(key) || /^(?:Digit|Numpad)([1-6])$/.exec(String(event.code || ""));
      if (digitMatch) {
        event.preventDefault();
        event.stopPropagation();
        const item = s4.palette.model && s4.palette.model.items[Number(digitMatch[1]) - 1];
        if (item) selectPaletteItem(item);
        return;
      }
    }

    // Ctrl/Meta/Alt modified keys are never `g`-sequences or the `?` help
    // shortcut (Ctrl/⌘+K was handled above). Clear any pending prefix and let
    // the browser/application keep the key.
    if (event.ctrlKey || event.metaKey || event.altKey) {
      if (s4.shortcutPrefix) clearShortcutPrefix();
      return;
    }

    if (key === "Escape") {
      if (activeOverlay) {
        ctrl.handleEscape(event);
        return;
      }
      if (currentWorkspaceTab() === "approvals" && byId("consoleApprovalPreview")) {
        const mem = reviewUiState();
        if (mem.composer && !reviewIsNarrow()) {
          event.preventDefault();
          event.stopPropagation();
          cancelReviewComposer();
          return;
        }
        if (normalizeSelection(mem.selection)) {
          event.preventDefault();
          event.stopPropagation();
          mem.selection = null;
          rerenderReviewView();
          return;
        }
      }
      // A pending `g` prefix is cancelled by Escape without leaving the
      // workspace (root Escape handling must not see this key).
      if (s4.shortcutPrefix === "g") {
        clearShortcutPrefix();
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      clearShortcutPrefix();
      return;
    }

    if (paletteOpen) {
      if (event.key === "Tab") {
        ctrl.trapTab(event);
        return;
      }
      if (event.key === "ArrowDown") {
        event.preventDefault();
        event.stopPropagation();
        movePaletteActive("down");
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        event.stopPropagation();
        movePaletteActive("up");
        return;
      }
      if (event.key === "Home") {
        event.preventDefault();
        event.stopPropagation();
        movePaletteActive("home");
        return;
      }
      if (event.key === "End") {
        event.preventDefault();
        event.stopPropagation();
        movePaletteActive("end");
        return;
      }
      if (event.key === "Enter") {
        event.preventDefault();
        event.stopPropagation();
        const model = s4.palette.model;
        const item = model && model.items[s4.palette.activeIndex];
        if (item) selectPaletteItem(item);
        else if (String(s4.palette.query || "").trim()) {
          // Stage 16: no-result new-task fallback (same action as the fallback button).
          closePalette({ restoreFocus: false });
          enterCreate();
        }
        return;
      }
      return;
    }

    if (activeOverlay) {
      // Confirm / dock / shortcuts: controller owns Tab trap and Escape; other
      // keys are left to the focused control inside the dialog.
      if (event.key === "Tab") ctrl.trapTab(event);
      return;
    }

    if (isEditableTarget(target)) {
      clearShortcutPrefix();
      return;
    }

    if (key.toLowerCase() === "c" && reviewCanUseShortcut()) {
      if (openReviewCommentForShortcut()) {
        event.preventDefault();
        event.stopPropagation();
      }
      return;
    }

    if (key === "?") {
      event.preventDefault();
      event.stopPropagation();
      openShortcuts();
      return;
    }

    const now = Date.now();
    const step = shortcutSequenceStep(
      s4.shortcutPrefix,
      key,
      now,
      s4.shortcutLastAt,
      SHORTCUT_SEQUENCE_TIMEOUT_MS
    );
    if (step.prefix === "g") {
      s4.shortcutPrefix = "g";
      s4.shortcutLastAt = step.lastAt;
      showShortcutHint();
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    if (s4.shortcutPrefix === "g") {
      clearShortcutPrefix();
      if (step.handled && step.view) {
        event.preventDefault();
        event.stopPropagation();
        switchView(step.view);
        return;
      }
      return;
    }
  }

  return {
    openNeedsDock, openShortcuts, renderNeedsDock, closeNeedsDock, closeShortcuts,
    clearShortcutPrefix, onStage4Keydown,
  };
}
