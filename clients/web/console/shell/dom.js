import { el } from "../core/dom.js";
import { issueOriginOf, cleanText } from "../core/format.js";
import { phaseLabelFor } from "../core/i18n.js";
import { t, locale } from "./language.js";

const VOLATILE_SIGNATURE_KEYS = new Set([
  "generatedAt",
  "serverTime",
  "remainingSeconds",
  "expiresAt",
  "ageSeconds",
  "countdown",
]);

function stableSignatureValue(value, depth = 0) {
  if (depth > 10) return null;
  if (Array.isArray(value)) {
    return value.map((item) => stableSignatureValue(item, depth + 1));
  }
  if (value && typeof value === "object") {
    const out = {};
    for (const [key, child] of Object.entries(value)) {
      if (VOLATILE_SIGNATURE_KEYS.has(key)) continue;
      out[key] = stableSignatureValue(child, depth + 1);
    }
    return out;
  }
  return value;
}

function approvalStateLabel(state, tFn = t) {
  const code = String(state || "").toUpperCase();
  if (code === "PENDING") return tFn("workspaceStatePending");
  if (code === "DECIDED") return tFn("workspaceStateDecided");
  return code || "unknown";
}

function isEditableTarget(target) {
  if (!target || typeof target !== "object") return false;
  const tag = typeof target.tagName === "string" ? target.tagName.toUpperCase() : "";
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  return target.isContentEditable === true;
}

function countdownSecondsFrom(deadline) {
  const end = Number(deadline || 0);
  if (!Number.isFinite(end) || end <= 0) return 0;
  return Math.max(0, Math.ceil((end - Date.now()) / 1000));
}

function countdownDeadlineAttr(seconds) {
  const value = Number(seconds);
  return Number.isFinite(value) && value >= 0
    ? String(Date.now() + Math.round(value * 1000))
    : "";
}

function iconNode(glyph) {
  return el("span", {
    className: "ac-nav-glyph",
    attrs: { "aria-hidden": "true" },
    text: glyph,
  });
}

function makeBadge(text, tone = "idle", title = "", extra = {}) {
  const attrs = {
    "data-tone": tone,
    title: title || undefined,
  };
  const dataset = {};
  for (const [key, value] of Object.entries(extra || {})) {
    if (value === undefined || value === null) continue;
    if (key.startsWith("data-")) {
      attrs[key] = String(value);
    } else {
      dataset[key] = String(value);
    }
  }
  return el("span", {
    className: `ac-badge ac-badge-${tone}`,
    text,
    attrs,
    dataset,
  });
}

function phaseTone(phase) {
  const value = String(phase || "").toUpperCase();
  if (["WAITING_DECISION", "AWAITING_ACCEPTANCE"].includes(value)) return "waiting";
  if (["QUEUED", "PREPARING", "RUNNING", "CORRECTING", "VERIFYING"].includes(value)) return "running";
  if (["DONE"].includes(value)) return "done";
  if (["BLOCKED", "FAILED"].includes(value)) return "blocked";
  if (["CANCELLED", "STOPPING"].includes(value)) return "idle";
  if (["HOLDING"].includes(value)) return "warning";
  return "idle";
}

function phaseBadge(phase, tFn = t) {
  const code = String(phase || "UNKNOWN").toUpperCase();
  return makeBadge(phaseLabelFor(locale, code), phaseTone(code), code, {
    phase: code,
  });
}

function issueElement(rawOrigin, { compact = false } = {}) {
  const origin = issueOriginOf(rawOrigin);
  if (!origin) return null;
  const text = compact
    ? t("badgeIssue", { number: origin.numberText })
    : t("needsYouIssue", { repo: origin.repo, number: origin.numberText });
  const tooltip = `${t("needsYouIssue", {
    repo: origin.repo,
    number: origin.numberText,
  })}${origin.title ? ` · ${origin.title}` : ""}`;
  if (origin.linkable) {
    return el("a", {
      className: "ac-badge ac-badge-idle ac-issue-link",
      text,
      attrs: {
        href: origin.url,
        target: "_blank",
        rel: "noopener noreferrer",
        title: tooltip,
        "aria-label": `${text} — ${t("openIssueAria", {
          repo: origin.repo,
          number: origin.numberText,
        })}`,
      },
      dataset: {
        issueRepo: origin.repo,
        issueNumber: origin.numberText,
        issueLinked: "true",
      },
    });
  }
  return el("span", {
    className: "ac-badge ac-badge-idle ac-issue-link",
    text,
    attrs: { title: tooltip, "data-issue-linked": "false" },
    dataset: {
      issueRepo: origin.repo,
      issueNumber: origin.numberText,
      issueLinked: "false",
    },
  });
}

function safeErrorText(error, fallbackKey = "errorGeneric") {
  if (!error) return t(fallbackKey);
  const message =
    typeof error === "string"
      ? error
      : typeof error.message === "string"
        ? error.message
        : "";
  if (!message) return t(fallbackKey);
  return cleanText(message, 300);
}

/* Views ------------------------------------------------------------------ */

function loadingBlock(text, key = "loading") {
  return el(
    "div",
    {
      className: "ac-loading",
      attrs: { role: "status", "aria-live": "polite", "data-state": "loading" },
      dataset: { loading: key },
    },
    [el("span", { className: "ac-spinner", attrs: { "aria-hidden": "true" } }), el("span", { text })]
  );
}

function errorBlock(message, { retryAction = "refresh" } = {}) {
  return el(
    "div",
    {
      className: "ac-error-box",
      id: "consoleError",
      attrs: { role: "alert", "data-state": "error" },
    },
    [
      el("span", { className: "ac-error-title", text: t("errorTitle") }),
      el("span", { text: message || t("errorGeneric") }),
      el(
        "button",
        {
          className: "ac-button",
          id: "consoleRetry",
          attrs: { type: "button", "data-action": retryAction },
          text: t("retry"),
        }
      ),
    ]
  );
}

function emptyBlock(key, title, body, cta = null) {
  const children = [
    el("p", { className: "ac-empty-title", text: title }),
    el("p", { className: "ac-empty-body", text: body }),
  ];
  if (cta) children.push(cta);
  return el(
    "div",
    {
      className: "ac-empty",
      attrs: { "data-empty": key, "data-state": "empty" },
    },
    children
  );
}

function isVisibleFocusTarget(node) {
  if (!node || typeof node.focus !== "function") return false;
  try {
    if (node.hidden || node.disabled) return false;
    if (node.closest && node.closest("[hidden]")) return false;
    const rects = typeof node.getClientRects === "function" ? node.getClientRects() : null;
    if (rects && rects.length === 0) return false;
    if (typeof globalThis.getComputedStyle === "function") {
      const style = globalThis.getComputedStyle(node);
      if (style && (style.display === "none" || style.visibility === "hidden")) return false;
    }
    return true;
  } catch {
    return false;
  }
}

function captureFocusSnapshot(container, previousView) {
  try {
    const active = document.activeElement;
    if (!active || !container || !container.contains(active)) return null;
    return {
      view: previousView,
      id: active.id || "",
      action: active.getAttribute ? active.getAttribute("data-action") || "" : "",
      taskId: active.getAttribute ? active.getAttribute("data-task-id") || "" : "",
      approvalId: active.getAttribute ? active.getAttribute("data-approval-id") || "" : "",
      nav: active.getAttribute ? active.getAttribute("data-nav") || "" : "",
      scrollY: globalThis.scrollY || 0,
    };
  } catch {
    return null;
  }
}

function restoreFocusAndScroll(container, snapshot, view) {
  if (!snapshot) return;
  if (snapshot.view !== view) return;
  try {
    const candidates = [];
    if (snapshot.id) candidates.push(container.querySelector(`#${snapshot.id}`));
    if (snapshot.action && snapshot.taskId) {
      candidates.push(
        container.querySelector(
          `[data-action="${snapshot.action}"][data-task-id="${snapshot.taskId}"]`
        )
      );
    }
    if (snapshot.action && snapshot.approvalId) {
      candidates.push(
        container.querySelector(
          `[data-action="${snapshot.action}"][data-approval-id="${snapshot.approvalId}"]`
        )
      );
    }
    if (snapshot.action) {
      candidates.push(...container.querySelectorAll(`[data-action="${snapshot.action}"]`));
    }
    if (snapshot.nav) {
      candidates.push(...container.querySelectorAll(`[data-nav="${snapshot.nav}"]`));
    }
    const target = candidates.find((node) => isVisibleFocusTarget(node));
    if (target) target.focus({ preventScroll: true });
    if (snapshot.scrollY > 0) globalThis.scrollTo(0, snapshot.scrollY);
  } catch {
    // Focus/scroll restoration is best-effort.
  }
}

function compactNodes(items = []) {
  const out = [];
  for (const item of Array.isArray(items) ? items : [items]) {
    if (Array.isArray(item)) out.push(...compactNodes(item));
    else if (item !== null && item !== undefined && item !== false) out.push(item);
  }
  return out;
}

function appendClean(node, ...items) {
  if (!node) return;
  const nodes = compactNodes(items);
  if (nodes.length) node.append(...nodes);
}

function replaceChildrenClean(node, ...items) {
  if (!node) return;
  node.replaceChildren(...compactNodes(items));
}

export {
  countdownSecondsFrom, countdownDeadlineAttr, iconNode, phaseBadge, makeBadge,
  issueElement, emptyBlock, safeErrorText, loadingBlock, errorBlock, stableSignatureValue,
  captureFocusSnapshot, restoreFocusAndScroll, approvalStateLabel, appendClean,
  isVisibleFocusTarget, phaseTone, replaceChildrenClean, isEditableTarget,
};
