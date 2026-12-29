/*
 * Stage 6 shared interaction primitives: tabs state machine, overlay/dialog
 * controller, promise-based confirm contract, canonical buttons, form fields,
 * state/notice components. Pure helpers are Node-testable; DOM builders use
 * textContent-only nodes and never HTML sinks. Server remains authoritative:
 * dialog helpers only collect confirmation and display errors; callers own all
 * writes and must never update state optimistically.
 */

import { el } from "./dom.js";

export const BUTTON_VARIANTS = Object.freeze(["primary", "secondary", "ghost", "danger", "link"]);
export const BUTTON_SIZES = Object.freeze(["sm", "md"]);
export const TAB_IDS = Object.freeze(["overview", "approvals", "evidence", "goal"]);
export const TABS = Object.freeze([
  { id: "overview", labelKey: "wbTabOverview", headingId: "consoleTabHeading-overview", panelId: "consoleTabPanel-overview" },
  { id: "approvals", labelKey: "wbTabApprovals", headingId: "consoleTabHeading-approvals", panelId: "consoleTabPanel-approvals" },
  { id: "evidence", labelKey: "wbTabEvidence", headingId: "consoleTabHeading-evidence", panelId: "consoleTabPanel-evidence" },
  { id: "goal", labelKey: "wbTabGoal", headingId: "consoleTabHeading-goal", panelId: "consoleTabPanel-goal" },
]);
export const CONFIRM_DEFAULT_REASON_MAX = 500;
export const CONFIRM_REASON_MAX_LIMIT = 4000;

export function normalizeTab(raw) {
  const value = String(raw === null || raw === undefined ? "" : raw).trim().toLowerCase();
  return TAB_IDS.includes(value) ? value : "overview";
}

/** `?approval=` always wins (Review/deep link opens Approvals); else `?tab=`. */
export function resolveInitialTab({ tab = "", approval = "" } = {}) {
  if (String(approval === null || approval === undefined ? "" : approval).trim()) return "approvals";
  return normalizeTab(tab);
}

/** Overview is the default and is omitted from the URL; others use ?tab=. */
export function tabUrlValue(tab) {
  const normalized = normalizeTab(tab);
  return normalized === "overview" ? "" : normalized;
}

export function tabIndex(tab) {
  const index = TAB_IDS.indexOf(normalizeTab(tab));
  return index < 0 ? 0 : index;
}

/** Arrow/Home/End navigation with automatic activation and wrap-around. */
export function nextTabKey(current, key) {
  const index = tabIndex(current);
  if (key === "ArrowRight" || key === "ArrowDown") return TAB_IDS[(index + 1) % TAB_IDS.length];
  if (key === "ArrowLeft" || key === "ArrowUp") return TAB_IDS[(index - 1 + TAB_IDS.length) % TAB_IDS.length];
  if (key === "Home") return TAB_IDS[0];
  if (key === "End") return TAB_IDS[TAB_IDS.length - 1];
  return normalizeTab(current);
}

export function tabsDomState(active, { approval = "" } = {}) {
  const selected = resolveInitialTab({ tab: active, approval });
  return {
    selected,
    urlValue: tabUrlValue(selected),
    tabs: TABS.map((tab) => ({
      ...tab,
      selected: tab.id === selected,
      tabindex: tab.id === selected ? "0" : "-1",
      controls: tab.panelId,
      controlsId: `consoleTab-${tab.id}`,
    })),
    panels: Object.fromEntries(TABS.map((tab) => [tab.id, { hidden: tab.id !== selected }])),
    headingFocusId: TABS.find((tab) => tab.id === selected).headingId,
  };
}

/* -------------------------------------------------------------- Buttons */

export function normalizeButtonVariant(variant) {
  const value = String(variant || "").trim().toLowerCase();
  return BUTTON_VARIANTS.includes(value) ? value : "secondary";
}

export function normalizeButtonSize(size) {
  const value = String(size || "").trim().toLowerCase();
  return BUTTON_SIZES.includes(value) ? value : "md";
}

export function buttonClasses(variant = "secondary", size = "md", extra = "") {
  return ["ac-btn", `ac-btn-${normalizeButtonVariant(variant)}`, `ac-btn-${normalizeButtonSize(size)}`, String(extra || "").trim()]
    .filter(Boolean)
    .join(" ");
}

export function buttonModel({ label = "", variant = "secondary", size = "md", disabled = false, disabledReason = "", busy = false, busyLabel = "" } = {}) {
  const v = normalizeButtonVariant(variant);
  const s = normalizeButtonSize(size);
  return {
    label: busy && busyLabel ? busyLabel : String(label || ""),
    variant: v,
    size: s,
    classes: buttonClasses(v, s),
    disabled: Boolean(disabled || busy),
    busy: Boolean(busy),
    disabledReason: String(disabledReason || ""),
    ariaBusy: busy ? "true" : undefined,
  };
}

/** Count primary buttons inside a list of elements/descriptors (budget check). */
export function primaryBudget(items = []) {
  let count = 0;
  for (const item of Array.isArray(items) ? items : []) {
    if (!item) continue;
    if (item.variant === "primary" || /(^|\s)ac-btn-primary(\s|$)/.test(String(item.className || item.classes || ""))) count += 1;
  }
  return count;
}

/* ------------------------------------------------------------ Confirm contract */

export function normalizeConfirmOptions(options = {}) {
  const opts = options && typeof options === "object" ? options : {};
  const reason = opts.reason && typeof opts.reason === "object" ? opts.reason : null;
  const target = opts.target && typeof opts.target === "object" ? opts.target : null;
  const toggle = opts.toggle && typeof opts.toggle === "object" ? opts.toggle : null;
  const consequences = (Array.isArray(opts.consequences) ? opts.consequences : [])
    .map((entry) => String(entry === null || entry === undefined ? "" : entry).replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .slice(0, 12);
  const variant = normalizeButtonVariant(opts.danger ? "danger" : opts.variant || "primary");
  const reasonMax = Math.max(1, Math.min(CONFIRM_REASON_MAX_LIMIT, Number(reason && reason.maxLength) || CONFIRM_DEFAULT_REASON_MAX));
  return {
    title: String(opts.title || "").trim(),
    summary: String(opts.summary || "").trim(),
    consequences,
    confirmLabel: String(opts.confirmLabel || "").trim(),
    cancelLabel: String(opts.cancelLabel || "").trim(),
    danger: Boolean(opts.danger),
    variant: variant === "danger" ? "danger" : "primary",
    reason: reason
      ? {
          label: String(reason.label || "").trim(),
          required: Boolean(reason.required),
          hint: String(reason.hint || "").trim(),
          placeholder: String(reason.placeholder || "").trim(),
          maxLength: reasonMax,
          value: String(reason.value || ""),
        }
      : null,
    target: target
      ? {
          label: String(target.label || "").trim(),
          options: (Array.isArray(target.options) ? target.options : [])
            .filter((item) => item && item.value !== undefined && item.value !== null)
            .map((item) => ({
              value: String(item.value),
              label: String(item.label || item.value),
              nodeId: item.nodeId !== undefined && item.nodeId !== null ? String(item.nodeId) : "",
              online: item.online === true ? true : item.online === false ? false : null,
              lastSeen: item.lastSeen !== undefined && item.lastSeen !== null ? String(item.lastSeen) : "",
              disabled: Boolean(item.disabled),
            }))
            .slice(0, 32),
          value: String(target.value || ""),
          required: Boolean(target.required),
        }
      : null,
    toggle: toggle
      ? { label: String(toggle.label || "").trim(), hint: String(toggle.hint || "").trim(), required: Boolean(toggle.required), checked: Boolean(toggle.checked) }
      : null,
    initialFocus: ["auto", "cancel", "reason", "target", "toggle"].includes(opts.initialFocus) ? opts.initialFocus : "auto",
    submitAttrs:
      opts.submitAttrs && typeof opts.submitAttrs === "object"
        ? Object.fromEntries(
            Object.entries(opts.submitAttrs)
              .filter(([key, value]) => /^data-[a-z0-9-]+$/.test(key) && value !== undefined && value !== null)
              .map(([key, value]) => [key, String(value)])
          )
        : null,
  };
}

export function normalizeConfirmText(raw, maxLength) {
  const limit = Math.max(1, Math.min(CONFIRM_REASON_MAX_LIMIT, Number(maxLength) || CONFIRM_DEFAULT_REASON_MAX));
  let text = String(raw === null || raw === undefined ? "" : raw).replace(/\r\n?/g, "\n");
  text = text.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "").replace(/[ \t]+$/gm, "").replace(/^\s+|\s+$/g, "");
  const tooLong = text.length > limit;
  return { text: tooLong ? text.slice(0, limit) : text, length: tooLong ? limit : text.length, tooLong };
}

/** Validate confirmation input; returns {ok, errorCode, errorKey, values}. */
export function validateConfirmInput(options, values = {}) {
  const opts = normalizeConfirmOptions(options);
  const result = { reason: "", target: opts.target ? opts.target.value : "", toggle: opts.toggle ? opts.toggle.checked : false };
  if (opts.reason) {
    const normalized = normalizeConfirmText(values.reason !== undefined ? values.reason : opts.reason.value, opts.reason.maxLength);
    result.reason = normalized.text;
    if (normalized.tooLong) return { ok: false, errorCode: "REASON_TOO_LONG", errorKey: "confirmErrorReasonTooLong", values: result };
    if (opts.reason.required && !normalized.text) return { ok: false, errorCode: "REASON_REQUIRED", errorKey: "confirmErrorReasonRequired", values: result };
  }
  if (opts.target) {
    const allowed = opts.target.options.map((item) => item.value);
    const value = String(values.target !== undefined ? values.target : opts.target.value);
    result.target = value;
    if (opts.target.required && !allowed.includes(value)) return { ok: false, errorCode: "TARGET_REQUIRED", errorKey: "confirmErrorTargetRequired", values: result };
  }
  if (opts.toggle) {
    const checked = values.toggle === undefined ? opts.toggle.checked : Boolean(values.toggle);
    result.toggle = checked;
    if (opts.toggle.required && !checked) return { ok: false, errorCode: "TOGGLE_REQUIRED", errorKey: "confirmErrorToggleRequired", values: result };
  }
  return { ok: true, errorCode: "", errorKey: "", values: result };
}

/** Pure confirm lifecycle: idle → submitting → success | error/stale → closed. */
export function confirmStateReducer(state = {}, action = {}) {
  const base = { phase: "idle", busy: false, error: "", errorCode: "", stale: false, values: { reason: "", target: "", toggle: false }, ...state };
  switch (action.type) {
    case "open":
      return { ...base, phase: "idle", busy: false, error: "", errorCode: "", stale: false, values: action.values || base.values };
    case "submit":
      return { ...base, phase: "submitting", busy: true, error: "", errorCode: "" };
    case "error":
      return { ...base, phase: action.stale ? "stale" : "error", busy: false, error: String(action.error || ""), errorCode: String(action.errorCode || ""), stale: Boolean(action.stale) };
    case "success":
      return { ...base, phase: "success", busy: false, error: "", errorCode: "", stale: false };
    case "close":
      return { ...base, phase: "closed", busy: false, error: "", errorCode: "", stale: false };
    default:
      return base;
  }
}

/* ---------------------------------------------------------------- Fields */

export function fieldIds(id) {
  const base = String(id || "field").trim() || "field";
  return {
    control: base,
    label: `${base}-label`,
    hint: `${base}-hint`,
    error: `${base}-error`,
    counter: `${base}-count`,
  };
}

export function fieldDescribedBy(ids, { hint = false, error = false, counter = false } = {}) {
  const list = [];
  if (hint) list.push(ids.hint);
  if (error) list.push(ids.error);
  if (counter) list.push(ids.counter);
  return list.join(" ");
}

export function fieldState({ value = "", maxLength = 0, required = false, error = "" } = {}) {
  const text = String(value === null || value === undefined ? "" : value);
  const max = Math.max(0, Number(maxLength) || 0);
  const length = text.length;
  const over = max > 0 && length > max;
  const emptyRequired = Boolean(required) && !text.trim();
  const errorCode = over ? "TOO_LONG" : emptyRequired && error ? "REQUIRED" : error ? "ERROR" : "";
  return {
    value: max > 0 && over ? text.slice(0, max) : text,
    length: max > 0 && over ? max : length,
    maxLength: max,
    remaining: max > 0 ? Math.max(0, max - length) : 0,
    counterText: max > 0 ? `${max > 0 && over ? max : length} / ${max}` : "",
    error: String(error || ""),
    errorCode,
    invalid: Boolean(error || over),
  };
}

/* ------------------------------------------------------- State / notices */

export const STATE_KINDS = Object.freeze(["loading", "error", "empty", "unavailable", "ready"]);

export function normalizeStateKind(kind) {
  const value = String(kind || "").trim().toLowerCase();
  return STATE_KINDS.includes(value) ? value : "ready";
}

export function noticeModel({ tone = "info", text = "", id = "" } = {}) {
  const safeTone = ["success", "info", "warning", "error"].includes(tone) ? tone : "info";
  return {
    id: String(id || ""),
    tone: safeTone,
    role: safeTone === "error" ? "alert" : "status",
    ariaLive: safeTone === "error" ? "assertive" : "polite",
    text: String(text || ""),
    autoDismiss: false,
  };
}

/* ------------------------------------------------------------- DOM builders */

export function uiButton({
  id = "",
  label = "",
  variant = "secondary",
  size = "md",
  icon = "",
  className = "",
  attrs = {},
  disabled = false,
  disabledReason = "",
  busy = false,
  busyLabel = "",
  focusKey = "",
  onClick = null,
} = {}) {
  const model = buttonModel({ label, variant, size, disabled, disabledReason, busy, busyLabel });
  const node = el("button", {
    className: `${model.classes}${className ? ` ${className}` : ""}`,
    id: id || undefined,
    attrs: {
      type: "button",
      "data-variant": model.variant,
      ...(busy ? { "aria-busy": "true" } : {}),
      ...(model.disabled ? { disabled: "disabled", "aria-disabled": "true" } : {}),
      ...(disabledReason ? { title: disabledReason, "data-disabled-reason": disabledReason } : {}),
      ...(focusKey ? { "data-focus-key": focusKey } : {}),
      ...attrs,
    },
  }, [
    ...(icon ? [el("span", { attrs: { "aria-hidden": "true" }, text: icon })] : []),
    el("span", { className: "ac-btn-label", text: model.label }),
  ]);
  if (typeof onClick === "function") node.addEventListener("click", onClick);
  return node;
}

export function uiField({
  id,
  ids: overrideIds = null,
  label = "",
  required = false,
  hint = "",
  error = "",
  errorCode = "",
  counter = "",
  control = null,
  className = "",
  labelTag = "label",
} = {}) {
  const ids = { ...fieldIds(id), ...(overrideIds && typeof overrideIds === "object" ? overrideIds : {}) };
  const describedBy = fieldDescribedBy(ids, { hint: Boolean(hint), error: Boolean(error), counter: Boolean(counter) });
  const wrapper = el("div", {
    className: `ac-field${error ? " ac-field-invalid" : ""}${className ? ` ${className}` : ""}`,
    attrs: { "data-field": id || "", "data-field-invalid": error ? "true" : "false" },
  });
  if (label) {
    const labelNode = el(labelTag, {
      className: "ac-field-label",
      attrs: { for: labelTag === "label" ? ids.control : undefined, id: ids.label },
    }, [
      el("span", { text: label }),
      required ? el("span", { className: "ac-field-required", attrs: { "aria-hidden": "true" }, text: " *" }) : null,
    ]);
    wrapper.append(labelNode);
  }
  if (control) {
    if (control.setAttribute) {
      control.id = ids.control;
      if (describedBy) control.setAttribute("aria-describedby", describedBy);
      if (required) control.setAttribute("aria-required", "true");
      if (error) control.setAttribute("aria-invalid", "true");
      else control.removeAttribute("aria-invalid");
    }
    wrapper.append(control);
  }
  if (hint) wrapper.append(el("p", { className: "ac-field-hint", id: ids.hint, text: hint }));
  if (error) {
    wrapper.append(
      el("p", {
        className: "ac-field-error",
        id: ids.error,
        attrs: { role: "alert", "data-field-error": errorCode || "ERROR" },
        text: error,
      })
    );
  }
  if (counter) {
    wrapper.append(el("p", { className: "ac-field-counter", id: ids.counter, attrs: { "data-field-counter": "true" }, text: counter }));
  }
  return wrapper;
}

export function uiStateView(kind, { id = "", title = "", body = "", code = "", retryLabel = "", onRetry = null, cta = null, reason = "", label = "" } = {}) {
  const normalized = normalizeStateKind(kind);
  if (normalized === "ready") return null;
  if (normalized === "loading") {
    return el("div", {
      className: "ac-state ac-state-loading",
      id: id || undefined,
      attrs: { role: "status", "aria-live": "polite", "data-state": "loading" },
    }, [
      el("span", { className: "ac-spinner", attrs: { "aria-hidden": "true" } }),
      el("span", { text: label || title || body || "" }),
    ]);
  }
  if (normalized === "error") {
    const children = [
      el("strong", { className: "ac-state-title", text: title || "Error" }),
      code ? el("code", { className: "ac-state-code ac-wb-mono", text: code }) : null,
      body ? el("p", { className: "ac-state-body", text: body }) : null,
    ].filter(Boolean);
    if (retryLabel && typeof onRetry === "function") {
      children.push(uiButton({ label: retryLabel, variant: "secondary", size: "sm", attrs: { "data-state-retry": "true" }, onClick: onRetry }));
    }
    return el("div", {
      className: "ac-state ac-state-error",
      id: id || undefined,
      attrs: { role: "alert", "data-state": "error", "data-code": code || "" },
    }, children);
  }
  if (normalized === "empty") {
    const children = [
      el("strong", { className: "ac-state-title", text: title || "" }),
      body ? el("p", { className: "ac-state-body", text: body }) : null,
    ].filter(Boolean);
    if (cta) children.push(cta);
    return el("div", { className: "ac-state ac-state-empty", id: id || undefined, attrs: { "data-state": "empty" } }, children);
  }
  // unavailable
  const children = [
    el("strong", { className: "ac-state-title", text: title || "" }),
    reason || body ? el("p", { className: "ac-state-body", text: reason || body }) : null,
  ].filter(Boolean);
  if (cta) children.push(cta);
  return el("div", { className: "ac-state ac-state-unavailable", id: id || undefined, attrs: { "data-state": "unavailable" } }, children);
}

export function uiNotice({ id = "", tone = "info", text = "", attrs = {} } = {}) {
  if (!text) return null;
  const model = noticeModel({ tone, text, id });
  return el("div", {
    className: "ac-notice",
    id: id || undefined,
    attrs: {
      role: model.role,
      "aria-live": model.ariaLive,
      "data-tone": model.tone,
      "data-notice": tone,
      ...attrs,
    },
    text,
  });
}

/* ------------------------------------------------- Overlay / dialog controller */

export function focusableIn(container) {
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

/** Pure Tab-cycle index helper (used by the controller and tests). */
export function trapFocusIndex(count, currentIndex, shiftKey = false) {
  const total = Math.max(0, Number(count) || 0);
  if (!total) return -1;
  const index = Math.max(0, Math.min(total - 1, Number(currentIndex) || 0));
  if (shiftKey) return index <= 0 ? total - 1 : index - 1;
  return index >= total - 1 ? 0 : index + 1;
}

/**
 * Single-overlay controller: one active dialog at a time, focus trap, Esc,
 * backdrop, focus return and mobile-sheet-compatible hooks.
 */
export function createOverlayController({ documentRef = typeof document !== "undefined" ? document : null } = {}) {
  const registry = new Map();
  let activeId = "";
  let opener = null;
  let fallbackFocus = null;

  function register(id, entry = {}) {
    registry.set(id, {
      id,
      dialog: entry.dialog || null,
      getPanel: typeof entry.getPanel === "function" ? entry.getPanel : () => entry.panel || null,
      initialFocus: entry.initialFocus || null,
      onRequestClose: typeof entry.onRequestClose === "function" ? entry.onRequestClose : null,
      canClose: typeof entry.canClose === "function" ? entry.canClose : () => true,
      fallbackFocus: entry.fallbackFocus || "",
    });
  }

  function get(id) {
    return registry.get(id) || null;
  }

  function getActive() {
    return activeId;
  }

  function isOpen(id) {
    return activeId === id;
  }

  function setBodyClass() {
    try {
      if (documentRef && documentRef.body) documentRef.body.classList.toggle("console-overlay-open", Boolean(activeId));
    } catch {
      // Ignore.
    }
  }

  function focusInitial(entry) {
    let target = null;
    if (entry.initialFocus) {
      try {
        target = typeof entry.initialFocus === "function" ? entry.initialFocus() : entry.initialFocus;
      } catch {
        target = null;
      }
    }
    if (!target) {
      const panel = entry.getPanel ? entry.getPanel() : null;
      target = panel ? focusableIn(panel)[0] : null;
    }
    if (target && typeof target.focus === "function") {
      try {
        target.focus({ preventScroll: true });
      } catch {
        // Best-effort.
      }
    }
  }

  function focusableTarget(target) {
    if (!target || typeof target.focus !== "function") return false;
    try {
      if (target.hidden === true) return false;
      if (typeof target.getClientRects === "function" && target.getClientRects().length === 0) return false;
      const view = documentRef && (documentRef.defaultView || globalThis);
      if (view && typeof view.getComputedStyle === "function") {
        const style = view.getComputedStyle(target);
        if (style && (style.display === "none" || style.visibility === "hidden")) return false;
      }
      return true;
    } catch {
      return false;
    }
  }

  function restoreFocus(entry) {
    let target = opener;
    if (target === documentRef.body || target === documentRef.documentElement) target = null;
    // Stage 8: an opener can live inside a menu that closed when the overlay
    // opened (profile menu → palette/shortcuts). A hidden/detached opener must
    // never silently swallow focus return; fall through to the visible fallback.
    if (!target || !documentRef || !documentRef.contains(target) || !focusableTarget(target)) {
      target = entry && entry.fallbackFocus && documentRef ? documentRef.getElementById(entry.fallbackFocus) : null;
    }
    if (target && focusableTarget(target)) {
      try {
        target.focus({ preventScroll: true });
      } catch {
        // Best-effort.
      }
    }
  }

  /** Close the active overlay via its own close path (keeps main state in sync). */
  function requestClose({ restoreFocus: wantRestore = true, reason = "api" } = {}) {
    if (!activeId) return false;
    const entry = registry.get(activeId);
    if (!entry) return false;
    if (reason !== "api" && entry.canClose && entry.canClose() === false) return false;
    if (entry.onRequestClose) {
      entry.onRequestClose({ reason, restoreFocus: wantRestore });
      return true;
    }
    return close(activeId, { restoreFocus: wantRestore });
  }

  function open(id, { opener: openerNode = null, fallbackFocus = "", focusTarget = null } = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    if (activeId && activeId !== id) {
      requestClose({ restoreFocus: false, reason: "switch" });
      // The active dialog refused to close (e.g. confirm in-flight): keep it.
      if (activeId && activeId !== id) return false;
    }
    opener = openerNode || (documentRef ? documentRef.activeElement : null);
    fallbackFocus = fallbackFocus || entry.fallbackFocus || "";
    activeId = id;
    if (entry.dialog) entry.dialog.hidden = false;
    setBodyClass();
    if (typeof focusTarget === "function") {
      let targetNode = null;
      try {
        targetNode = focusTarget();
      } catch {
        targetNode = null;
      }
      if (targetNode && typeof targetNode.focus === "function") {
        try {
          targetNode.focus({ preventScroll: true });
        } catch {
          // Best-effort.
        }
      }
    } else if (focusTarget && typeof focusTarget.focus === "function") {
      try {
        focusTarget.focus({ preventScroll: true });
      } catch {
        // Ignore.
      }
    } else {
      focusInitial(entry);
    }
    return true;
  }

  function close(id, { restoreFocus: wantRestore = true } = {}) {
    const entry = registry.get(id);
    if (!entry) return false;
    if (entry.dialog) entry.dialog.hidden = true;
    if (activeId === id) {
      activeId = "";
      setBodyClass();
      if (wantRestore) restoreFocus(entry);
      opener = null;
      fallbackFocus = "";
    }
    return true;
  }

  function trapTab(event) {
    if (!activeId) return false;
    const entry = registry.get(activeId);
    const panel = entry && entry.getPanel ? entry.getPanel() : null;
    if (!panel) return false;
    const nodes = focusableIn(panel);
    if (!nodes.length) {
      if (event && event.preventDefault) event.preventDefault();
      return true;
    }
    const active = documentRef ? documentRef.activeElement : null;
    const index = Math.max(0, nodes.indexOf(active));
    const inPanel = nodes.includes(active);
    if (event && event.preventDefault) {
      if (!inPanel || (event.shiftKey ? index === 0 : index === nodes.length - 1)) {
        event.preventDefault();
        event.stopPropagation();
        nodes[trapFocusIndex(nodes.length, inPanel ? index : event.shiftKey ? nodes.length - 1 : 0, Boolean(event.shiftKey))].focus();
        return true;
      }
    }
    return false;
  }

  function handleEscape(event) {
    if (!activeId) return false;
    const entry = registry.get(activeId);
    if (entry && entry.canClose && entry.canClose() === false) {
      if (event) {
        event.preventDefault();
        event.stopPropagation();
      }
      return true;
    }
    if (event) {
      event.preventDefault();
      event.stopPropagation();
    }
    requestClose({ restoreFocus: true, reason: "escape" });
    return true;
  }

  function handleBackdrop(event) {
    if (!activeId) return false;
    const entry = registry.get(activeId);
    if (entry && entry.canClose && entry.canClose() === false) {
      if (event) {
        event.preventDefault();
        event.stopPropagation();
      }
      return true;
    }
    if (event) {
      event.preventDefault();
      event.stopPropagation();
    }
    requestClose({ restoreFocus: true, reason: "backdrop" });
    return true;
  }

  function handleTab(event) {
    if (!activeId) return false;
    return trapTab(event);
  }

  function handleKeydown(event) {
    if (!activeId) return false;
    if (event.key === "Escape") return handleEscape(event);
    if (event.key === "Tab") return trapTab(event);
    return false;
  }

  return {
    register,
    get,
    getActive,
    isOpen,
    open,
    close,
    requestClose,
    trapTab,
    handleEscape,
    handleBackdrop,
    handleTab,
    handleKeydown,
  };
}
