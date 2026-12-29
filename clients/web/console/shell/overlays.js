import { byId, el } from "../core/dom.js";
import {
  createOverlayController, uiField, uiButton, validateConfirmInput,
  normalizeConfirmOptions,
} from "../core/ui.js";
import { t } from "./language.js";

/* ---------------------------------------------------------- Focus helpers */

function stage4Focusable(container) {
  if (!container) return [];
  const selector = [
    "button:not([disabled])",
    "[href]",
    "input:not([disabled])",
    "select:not([disabled])",
    "textarea:not([disabled])",
    '[tabindex]:not([tabindex="-1"])',
  ].join(",");
  return [...container.querySelectorAll(selector)].filter((node) => {
    if (node.hidden || (node.closest && node.closest("[hidden]"))) return false;
    try {
      const style = window.getComputedStyle(node);
      if (style.display === "none" || style.visibility === "hidden") return false;
      const rect = node.getBoundingClientRect();
      return rect.width > 0 || rect.height > 0;
    } catch {
      return true;
    }
  });
}

function trapFocusWithin(container, event) {
  if (!container || event.key !== "Tab") return false;
  const nodes = stage4Focusable(container);
  if (!nodes.length) {
    event.preventDefault();
    return true;
  }
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  const active = document.activeElement;
  if (event.shiftKey) {
    if (active === first || !container.contains(active)) {
      event.preventDefault();
      last.focus();
      return true;
    }
  } else if (active === last || !container.contains(active)) {
    event.preventDefault();
    first.focus();
    return true;
  }
  return false;
}

function restoreStage4Focus(target, fallbackId) {
  let node =
    target &&
    typeof target.focus === "function" &&
    target !== document.body &&
    target !== document.documentElement
      ? target
      : null;
  if (!node || !document.contains(node)) node = fallbackId ? byId(fallbackId) : null;
  if (node && typeof node.focus === "function") {
    try {
      node.focus({ preventScroll: true });
    } catch {
      // Best-effort.
    }
  }
}

function readConfirmValues() {
  const reason = byId("consoleConfirmReason");
  const target = byId("consoleConfirmTarget");
  const toggle = byId("consoleConfirmToggle");
  return {
    reason: reason ? String(reason.value || "") : "",
    target: target ? String(target.value || "") : "",
    toggle: toggle ? Boolean(toggle.checked) : false,
  };
}

function focusConfirmError() {
  const errNode = byId("consoleConfirmError");
  if (errNode && typeof errNode.focus === "function") {
    try {
      errNode.focus({ preventScroll: true });
    } catch {
      // Best-effort.
    }
  }
}

function confirmStaleCopy(hooks, outcomeError = "") {
  const staleKey = (hooks && hooks.staleErrorKey) || "confirmErrorStale";
  const hintKey = (hooks && hooks.refreshHintKey) || "confirmErrorRefreshHint";
  // Server conflict/refresh messages already carry their own "refreshed;
  // review/retry" recovery sentence (and conflict code); do not append a second
  // recovery sentence. Pre-check stale has no server message, so show the stale
  // sentence plus the short refresh hint.
  if (outcomeError) {
    const hasRecovery = /refresh|review|retry|reopen|刷新|查看|审阅|重试|重新/i.test(outcomeError);
    return hasRecovery ? outcomeError : `${outcomeError} ${t(hintKey)}`;
  }
  return `${t(staleKey)} ${t(hintKey)}`;
}

export function createOverlays({
  readConnection, closePalette, closeNeedsDock, closeShortcuts, cancelReviewComposer,
  clearShortcutPrefix,
}) {
  function cancelOpenStage3bConfirmations() {
    const active = stageOverlayController ? stageOverlayController.getActive() : "";
    if (active === "confirm" && confirmSession) {
      cancelConfirmDialog();
      return true;
    }
    return false;
  }

  let overlayState = null;
  function peekStage4() {
    return overlayState;
  }

  function stageOverlayActive() {
    return stageOverlayController ? stageOverlayController.getActive() : "";
  }

  /* ====================================================================== *
   * Stage 4 control/utility layer: command palette, Needs-you dock,
   * workbench section nav, keyboard shortcuts/help, decision preflight,
   * offline banner. Navigation/refresh/prefs only; no writes or server search.
   * ====================================================================== */

  function stage4State() {
    if (!overlayState) {
      overlayState = {
        palette: { open: false, query: "", activeIndex: 0, returnFocus: null, model: null, tab: "all", expanded: false, frozenIds: [] },
        dock: { open: false, returnFocus: null, focusKey: "" },
        shortcuts: { open: false, returnFocus: null },
        sectionActive: "",
        reviewNotes: {},
        shortcutPrefix: "",
        shortcutLastAt: 0,
        shortcutHintTimer: null,
      };
    }
    return overlayState;
  }

  let stageOverlayController = null;
  let confirmSession = null;
  let confirmBusy = false;
  let confirmStale = false;

  function overlayController() {
    if (!stageOverlayController) stageOverlayController = createOverlayController();
    return stageOverlayController;
  }

  function hasOpenStage4Overlay() {
    const s4 = stage4State();
    const active = stageOverlayController ? stageOverlayController.getActive() : "";
    return Boolean(active || s4.palette.open || s4.dock.open || s4.shortcuts.open);
  }

  function setOverlayOpenClass() {
    try {
      document.body.classList.toggle("console-overlay-open", hasOpenStage4Overlay());
    } catch {
      // Ignore in non-browser environments.
    }
  }

  function updateStage4OfflineBanner() {
    const banner = byId("consoleOfflineBanner");
    if (!banner) return;
    let offline = readConnection() === "offline";
    try {
      if (typeof navigator !== "undefined" && navigator.onLine === false) offline = true;
    } catch {
      // navigator unavailable: rely on readConnection().
    }
    banner.hidden = !offline;
    banner.dataset.offline = offline ? "true" : "false";
    if (offline) {
      const text = t("offlineShellBanner");
      if (banner.textContent !== text) banner.textContent = text;
    }
    // The banner is an in-flow, non-interactive status bar above the shell
    // (see mountShell), so it never covers the topbar or intercepts clicks.
    try {
      document.body.classList.toggle("console-offline", offline);
    } catch {
      // Ignore in non-browser environments.
    }
  }

  /* -------------------------------------------------------- Stage 4 overlays */

  function buildStage4Overlays() {
    const offline = el("div", {
      className: "ac-offline-banner",
      id: "consoleOfflineBanner",
      attrs: { role: "status", "aria-live": "polite", "data-offline": "false" },
      hidden: true,
    });
    const palette = el("div", {
      className: "ac-overlay ac-palette",
      id: "consolePalette",
      attrs: { role: "dialog", "aria-modal": "true", "aria-labelledby": "consolePaletteTitle", "aria-describedby": "consolePaletteNote" },
      hidden: true,
    }, [
      el("div", { className: "ac-overlay-backdrop", id: "consolePaletteBackdrop", attrs: { "data-overlay-backdrop": "true", "data-palette-backdrop": "true" } }),
      el("div", { className: "ac-palette-panel", id: "consolePalettePanel", role: "document" }),
    ]);
    const dock = el("div", {
      className: "ac-overlay ac-needs-dock",
      id: "consoleNeedsDock",
      attrs: { role: "dialog", "aria-modal": "true", "aria-labelledby": "consoleNeedsDockTitle" },
      hidden: true,
    }, [
      el("div", { className: "ac-overlay-backdrop", id: "consoleNeedsDockBackdrop", attrs: { "data-overlay-backdrop": "true", "data-needs-backdrop": "true" } }),
      el("div", { className: "ac-needs-dock-panel", id: "consoleNeedsDockPanel", role: "document" }),
    ]);
    const shortcuts = el("div", {
      className: "ac-overlay ac-shortcuts",
      id: "consoleShortcutsDialog",
      attrs: { role: "dialog", "aria-modal": "true", "aria-labelledby": "consoleShortcutsTitle" },
      hidden: true,
    }, [
      el("div", { className: "ac-overlay-backdrop", id: "consoleShortcutsBackdrop", attrs: { "data-overlay-backdrop": "true", "data-shortcuts-backdrop": "true" } }),
      el("div", { className: "ac-shortcuts-panel", id: "consoleShortcutsPanel", role: "document" }),
    ]);
    const hint = el("div", {
      className: "ac-shortcut-hint",
      id: "consoleShortcutHint",
      attrs: { role: "status", "aria-live": "polite" },
      hidden: true,
    });
    const confirm = el("div", {
      className: "ac-overlay ac-confirm",
      id: "consoleConfirmDialog",
      attrs: {
        role: "alertdialog",
        "aria-modal": "true",
        "aria-labelledby": "consoleConfirmTitle",
        "aria-describedby": "consoleConfirmSummary consoleConfirmConsequences",
      },
      hidden: true,
    }, [
      el("div", {
        className: "ac-overlay-backdrop",
        id: "consoleConfirmBackdrop",
        attrs: { "data-overlay-backdrop": "true", "data-confirm-backdrop": "true" },
      }),
      el("div", { className: "ac-confirm-panel", id: "consoleConfirmPanel", role: "document" }),
    ]);
    const reviewSheet = el("div", {
      className: "ac-overlay ac-review-sheet",
      id: "consoleReviewCommentSheetDialog",
      attrs: {
        role: "dialog",
        "aria-modal": "true",
        "aria-labelledby": "consoleReviewCommentSheetTitle",
        "aria-describedby": "consoleReviewCommentSheetLabel consoleReviewCommentSheetHint",
      },
      hidden: true,
    }, [
      el("div", {
        className: "ac-overlay-backdrop",
        id: "consoleReviewCommentSheetBackdrop",
        attrs: { "data-overlay-backdrop": "true", "data-review-sheet-backdrop": "true" },
      }),
      el("div", {
        className: "ac-review-sheet-panel",
        id: "consoleReviewCommentSheetPanel",
        role: "document",
        attrs: { tabindex: "0" },
      }),
    ]);
    const ctrl = overlayController();
    ctrl.register("palette", {
      dialog: palette,
      getPanel: () => byId("consolePalettePanel"),
      initialFocus: () => byId("consolePaletteInput"),
      onRequestClose: ({ restoreFocus }) => closePalette({ restoreFocus: restoreFocus !== false }),
      fallbackFocus: "consoleProfileMenuButton",
    });
    ctrl.register("dock", {
      dialog: dock,
      getPanel: () => byId("consoleNeedsDockPanel"),
      initialFocus: () => byId("consoleNeedsDockClose"),
      onRequestClose: ({ restoreFocus }) => closeNeedsDock({ restoreFocus: restoreFocus !== false }),
      fallbackFocus: "consoleTopbarNeeds",
    });
    ctrl.register("shortcuts", {
      dialog: shortcuts,
      getPanel: () => byId("consoleShortcutsPanel"),
      initialFocus: () => byId("consoleShortcutsClose"),
      onRequestClose: ({ restoreFocus }) => closeShortcuts({ restoreFocus: restoreFocus !== false }),
      fallbackFocus: "consoleProfileMenuButton",
    });
    ctrl.register("confirm", {
      dialog: confirm,
      getPanel: () => byId("consoleConfirmPanel"),
      initialFocus: () => confirmInitialFocus(),
      canClose: () => !confirmBusy,
      onRequestClose: () => cancelConfirmDialog(),
      fallbackFocus: "consoleApprovalsTitle",
    });
    ctrl.register("reviewComment", {
      dialog: reviewSheet,
      getPanel: () => byId("consoleReviewCommentSheetPanel"),
      initialFocus: () => byId("consoleReviewCommentSheetPanel"),
      canClose: () => true,
      onRequestClose: ({ restoreFocus }) => cancelReviewComposer({ fromOverlay: true, restoreFocus: restoreFocus !== false }),
      fallbackFocus: "consoleReviewChangesToggle",
    });
    // One shared backdrop/outside-panel handler for every overlay dialog.
    for (const dialog of [palette, dock, shortcuts, confirm, reviewSheet]) {
      dialog.addEventListener("click", (event) => {
        const targetEl = event.target;
        if (!targetEl) return;
        if (targetEl === dialog || (targetEl.matches && targetEl.matches("[data-overlay-backdrop]"))) {
          ctrl.handleBackdrop(event);
        }
      });
    }
    return [offline, palette, dock, shortcuts, confirm, reviewSheet, hint];
  }

  function closeStage4Overlays({ restoreFocus = false } = {}) {
    const s4 = stage4State();
    if (overlayController().getActive() === "reviewComment") {
      cancelReviewComposer({ fromOverlay: true, restoreFocus: false });
    }
    if (confirmSession) cancelConfirmDialog({ restoreFocus: false });
    if (s4.palette.open) closePalette({ restoreFocus });
    if (s4.dock.open) closeNeedsDock({ restoreFocus });
    if (s4.shortcuts.open) closeShortcuts({ restoreFocus });
    clearShortcutPrefix();
    setOverlayOpenClass();
  }

  /* ====================================================================== *
   * Stage 6A shared confirm dialog (promise-based) + approval veto confirm.
   * One overlay controller (palette/dock/help/confirm); inline error/in-flight/
   * stale handling; no optimistic state; caller owns the server write.
   * ====================================================================== */

  function confirmInitialFocus() {
    const opts = confirmSession && confirmSession.opts ? confirmSession.opts : null;
    if (!opts) return byId("consoleConfirmCancel");
    if (opts.initialFocus === "cancel") return byId("consoleConfirmCancel");
    if (opts.initialFocus === "reason" && byId("consoleConfirmReason")) return byId("consoleConfirmReason");
    if (opts.initialFocus === "target" && byId("consoleConfirmTarget")) return byId("consoleConfirmTarget");
    if (opts.initialFocus === "toggle" && byId("consoleConfirmToggle")) return byId("consoleConfirmToggle");
    // auto: first meaningful field, else Cancel.
    return (
      byId("consoleConfirmReason") ||
      byId("consoleConfirmTarget") ||
      byId("consoleConfirmToggle") ||
      byId("consoleConfirmCancel")
    );
  }

  function updateConfirmReasonCounter() {
    const session = confirmSession;
    const reason = byId("consoleConfirmReason");
    const counter = byId("consoleConfirmReasonCount");
    if (!session || !session.opts.reason || !reason || !counter) return;
    const max = session.opts.reason.maxLength;
    const length = String(reason.value || "").length;
    counter.textContent = `${length} / ${max}`;
    const over = length > max;
    if (over) counter.dataset.over = "true";
    else delete counter.dataset.over;
  }

  function updateConfirmDialogState({ busy = false, stale = false, error = "", errorCode = "" } = {}) {
    const session = confirmSession;
    if (!session) return;
    confirmBusy = Boolean(busy);
    confirmStale = Boolean(stale);
    const panel = byId("consoleConfirmPanel");
    if (panel) panel.setAttribute("aria-busy", busy ? "true" : "false");
    const errNode = byId("consoleConfirmError");
    if (errNode) {
      errNode.textContent = error || "";
      errNode.hidden = !error;
      errNode.dataset.code = error ? (stale ? "STALE" : errorCode || "ERROR") : "";
    }
    const submit = byId("consoleConfirmSubmit");
    if (submit) {
      const labelNode = submit.querySelector(".ac-btn-label");
      const label = busy ? t("confirmSubmitting") : session.opts.confirmLabel;
      if (labelNode) labelNode.textContent = label;
      else submit.textContent = label;
      submit.disabled = Boolean(busy || stale);
      submit.setAttribute("aria-disabled", busy || stale ? "true" : "false");
      if (busy) submit.setAttribute("aria-busy", "true");
      else submit.removeAttribute("aria-busy");
      submit.dataset.stale = stale ? "true" : "false";
    }
    const cancel = byId("consoleConfirmCancel");
    if (cancel) {
      cancel.disabled = Boolean(busy);
      cancel.setAttribute("aria-disabled", busy ? "true" : "false");
    }
    const close = byId("consoleConfirmClose");
    if (close) {
      close.disabled = Boolean(busy);
      close.setAttribute("aria-disabled", busy ? "true" : "false");
    }
    for (const id of ["consoleConfirmReason", "consoleConfirmTarget", "consoleConfirmToggle"]) {
      const input = byId(id);
      if (input) input.disabled = Boolean(busy || stale);
    }
  }

  function renderConfirmDialogContent(opts) {
    const panel = byId("consoleConfirmPanel");
    if (!panel) return;
    const children = [];
    children.push(
      el("div", { className: "ac-overlay-head" }, [
        el("h2", { className: "ac-overlay-title", id: "consoleConfirmTitle", text: opts.title }),
        el("button", {
          className: "ac-icon-button ac-overlay-close",
          id: "consoleConfirmClose",
          attrs: { type: "button", "aria-label": t("confirmClose") },
          text: "✕",
          on: {
            click: (event) => {
              event.preventDefault();
              cancelConfirmDialog();
            },
          },
        }),
      ])
    );
    children.push(el("p", { className: "ac-wb-hint", id: "consoleConfirmSummary", attrs: { hidden: !opts.summary }, text: opts.summary }));
    if (opts.consequences.length) {
      const list = el("ul", { className: "ac-confirm-consequences", id: "consoleConfirmConsequences" });
      for (const entry of opts.consequences) {
        list.append(el("li", { attrs: { "data-confirm-consequence": "true" }, text: entry }));
      }
      children.push(list);
    } else {
      children.push(el("ul", { className: "ac-confirm-consequences", id: "consoleConfirmConsequences", hidden: true }));
    }
    const contentNodes = confirmSession && Array.isArray(confirmSession.contentNodes) ? confirmSession.contentNodes : [];
    const contentHost = el("div", {
      className: "ac-confirm-content",
      id: "consoleConfirmContent",
      attrs: { hidden: contentNodes.length === 0 },
    });
    if (contentNodes.length) contentHost.append(...contentNodes);
    children.push(contentHost);
    const fields = el("div", { className: "ac-confirm-fields", id: "consoleConfirmFields" });
    if (opts.reason) {
      const control = el("textarea", {
        className: "ac-wb-textarea",
        id: "consoleConfirmReason",
        attrs: {
          rows: "3",
          maxlength: String(opts.reason.maxLength),
          placeholder: opts.reason.placeholder || undefined,
          "data-focus-key": "confirm-reason",
        },
        value: opts.reason.value || "",
      });
      control.addEventListener("input", () => {
        updateConfirmReasonCounter();
        const error = byId("consoleConfirmReasonError");
        if (error) error.hidden = true;
      });
      fields.append(
        uiField({
          id: "consoleConfirmReason",
          ids: {
            control: "consoleConfirmReason",
            label: "consoleConfirmReasonLabel",
            hint: "consoleConfirmReasonHint",
            error: "consoleConfirmReasonError",
            counter: "consoleConfirmReasonCount",
          },
          label: opts.reason.label || t("wbReasonLabel"),
          required: opts.reason.required,
          hint: opts.reason.hint,
          counter: `${String(opts.reason.value || "").length} / ${opts.reason.maxLength}`,
          control,
        })
      );
    }
    if (opts.target) {
      const select = el("select", {
        className: "ac-wb-select",
        id: "consoleConfirmTarget",
        attrs: { "data-focus-key": "confirm-target" },
      });
      for (const item of opts.target.options) {
        const optionAttrs = { value: item.value };
        if (item.nodeId) optionAttrs["data-node-id"] = item.nodeId;
        if (item.online !== null && item.online !== undefined) optionAttrs["data-online"] = String(item.online);
        if (item.lastSeen) optionAttrs["data-last-seen"] = item.lastSeen;
        if (item.disabled) optionAttrs.disabled = "disabled";
        const option = el("option", { attrs: optionAttrs, text: item.label });
        if (item.value === opts.target.value) option.selected = true;
        select.append(option);
      }
      fields.append(
        uiField({
          id: "consoleConfirmTarget",
          ids: {
            control: "consoleConfirmTarget",
            label: "consoleConfirmTargetLabel",
            hint: "consoleConfirmTargetHint",
            error: "consoleConfirmTargetError",
            counter: "",
          },
          label: opts.target.label || t("wbTargetLabel"),
          required: opts.target.required,
          control: select,
        })
      );
    }
    if (opts.toggle) {
      const box = el("input", {
        id: "consoleConfirmToggle",
        attrs: { type: "checkbox", "data-focus-key": "confirm-toggle" },
      });
      box.checked = Boolean(opts.toggle.checked);
      fields.append(
        el("div", { className: "ac-field ac-field-toggle", attrs: { "data-field": "consoleConfirmToggle" } }, [
          el("label", { className: "ac-field-toggle-label", attrs: { for: "consoleConfirmToggle" } }, [
            box,
            el("span", { text: opts.toggle.label }),
            opts.toggle.required ? el("span", { className: "ac-field-required", attrs: { "aria-hidden": "true" }, text: " *" }) : null,
          ]),
          opts.toggle.hint ? el("p", { className: "ac-field-hint", id: "consoleConfirmToggleHint", text: opts.toggle.hint }) : null,
        ])
      );
    }
    children.push(fields);
    children.push(
      el("p", {
        className: "ac-wb-alert ac-confirm-error",
        id: "consoleConfirmError",
        attrs: { role: "alert", "data-tone": "warning", tabindex: "-1", hidden: true },
        text: "",
      })
    );
    children.push(
      el("div", { className: "ac-confirm-actions" }, [
        uiButton({
          id: "consoleConfirmCancel",
          label: opts.cancelLabel || t("confirmCancel"),
          variant: "secondary",
          size: "md",
          attrs: { "data-confirm-action": "cancel", "data-focus-key": "confirm-cancel" },
          onClick: (event) => {
            event.preventDefault();
            cancelConfirmDialog();
          },
        }),
        uiButton({
          id: "consoleConfirmSubmit",
          label: opts.confirmLabel,
          variant: opts.danger ? "danger" : "primary",
          size: "md",
          attrs: { ...(opts.submitAttrs || {}), "data-confirm-action": "confirm", "data-focus-key": "confirm-submit" },
          onClick: (event) => {
            event.preventDefault();
            void handleConfirmSubmit();
          },
        }),
      ])
    );
    panel.replaceChildren(...children);
  }

  function cancelConfirmDialog({ restoreFocus = true } = {}) {
    if (!confirmSession) {
      overlayController().close("confirm", { restoreFocus: Boolean(restoreFocus) });
      return;
    }
    if (confirmBusy) return;
    const session = confirmSession;
    const values = readConfirmValues();
    confirmSession = null;
    confirmBusy = false;
    confirmStale = false;
    overlayController().close("confirm", { restoreFocus: Boolean(restoreFocus) });
    if (session.resolve) session.resolve({ confirmed: false, values, cancelled: true });
  }

  async function handleConfirmSubmit() {
    if (!confirmSession || confirmBusy || confirmStale) return;
    const session = confirmSession;
    const opts = session.opts;
    const hooks = session.hooks || {};
    const values = readConfirmValues();
    const checked = validateConfirmInput(opts, values);
    if (!checked.ok) {
      const msg = t(checked.errorKey || "confirmErrorGeneric");
      updateConfirmDialogState({
        busy: false,
        stale: false,
        error: msg,
        errorCode: checked.errorCode || "ERROR",
      });
      focusConfirmError();
      return;
    }
    const staleNow = typeof hooks.isStale === "function" ? Boolean(hooks.isStale(checked.values)) : false;
    if (staleNow) {
      confirmBusy = false;
      confirmStale = true;
      updateConfirmDialogState({
        busy: false,
        stale: true,
        error: confirmStaleCopy(hooks),
      });
      focusConfirmError();
      if (typeof hooks.staleRefresh === "function") {
        try {
          await hooks.staleRefresh(checked.values);
        } catch {
          // Refresh is best-effort; the stale error stays visible.
        }
      }
      return;
    }
    updateConfirmDialogState({ busy: true, stale: false, error: "" });
    let outcome = { ok: true };
    try {
      if (typeof hooks.onConfirm === "function") outcome = (await hooks.onConfirm(checked.values)) || { ok: true };
    } catch (error) {
      outcome = { ok: false, error: (error && error.message) || t("confirmErrorGeneric"), stale: Boolean(error && error.stale) };
    }
    if (!outcome || outcome.ok === false || outcome.confirmed === false) {
      confirmBusy = false;
      const stale = Boolean(outcome && outcome.stale);
      const message = stale
        ? confirmStaleCopy(hooks, (outcome && outcome.error) || "")
        : (outcome && outcome.error) || t("confirmErrorGeneric");
      updateConfirmDialogState({ busy: false, stale, error: message });
      focusConfirmError();
      if (stale && typeof hooks.staleRefresh === "function") {
        try {
          await hooks.staleRefresh(checked.values);
        } catch {
          // Best-effort.
        }
      }
      return;
    }
    confirmBusy = false;
    confirmStale = false;
    confirmSession = null;
    overlayController().close("confirm", { restoreFocus: false });
    if (session.resolve) session.resolve({ confirmed: true, values: checked.values, outcome });
    if (typeof hooks.afterClose === "function") {
      try {
        hooks.afterClose(outcome);
      } catch {
        // Best-effort focus.
      }
    }
  }

  async function openConfirmDialog(options, hooks = {}) {
    const contentNodes = Array.isArray(options && options.contentNodes) ? options.contentNodes.filter(Boolean) : [];
    const opts = normalizeConfirmOptions(options);
    if (!opts.title || !opts.confirmLabel) {
      throw new Error("confirm dialog requires title and confirmLabel");
    }
    closeStage4Overlays({ restoreFocus: false });
    const opener = document.activeElement;
    confirmBusy = false;
    confirmStale = false;
    confirmSession = { opts, hooks, contentNodes, resolve: null };
    renderConfirmDialogContent(opts);
    updateConfirmReasonCounter();
    updateConfirmDialogState({ busy: false, stale: false, error: "" });
    const opened = overlayController().open("confirm", {
      opener,
      fallbackFocus: hooks.fallbackFocus || "consoleApprovalsTitle",
      focusTarget: () => confirmInitialFocus(),
    });
    if (!opened) {
      confirmSession = null;
      return { confirmed: false, values: { reason: "", target: "", toggle: false }, cancelled: true };
    }
    return new Promise((resolve) => {
      if (confirmSession) confirmSession.resolve = resolve;
      else resolve({ confirmed: false, values: { reason: "", target: "", toggle: false }, cancelled: true });
    });
  }

  return {
    buildStage4Overlays, stage4State, updateStage4OfflineBanner, peekStage4,
    closeStage4Overlays, overlayController, hasOpenStage4Overlay, openConfirmDialog,
    stageOverlayActive, cancelConfirmDialog, setOverlayOpenClass,
    cancelOpenStage3bConfirmations,
  };
}
