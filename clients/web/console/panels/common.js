import { humanCountdownParts, humanCountdownPartsFromDeadline } from "../core/defaultview.js";
import { el, byId } from "../core/dom.js";
import { formatTime } from "../core/format.js";
import { phaseLabelFor } from "../core/i18n.js";
import {
  upperCode, approvalKindLabelKey, singleLine as wbSingleLine, approvalStateLabelKey,
  approvalChoiceLabelKey,
} from "../core/workbench.js";
import { t, locale } from "../shell/language.js";

function wbKindText(kind) {
  const code = upperCode(kind, 64);
  const key = approvalKindLabelKey(code);
  return key ? t(key) : wbSingleLine(code || "—", 64);
}

function wbStateText(value) {
  const code = upperCode(value, 32);
  const key = approvalStateLabelKey(code);
  return key ? t(key) : wbSingleLine(code || "—", 32);
}

function wbChoiceText(choice) {
  const code = upperCode(choice, 32);
  const key = approvalChoiceLabelKey(code);
  return key ? t(key) : wbSingleLine(code || "—", 32);
}

/** Semantic base label for confirmation copy (no doubled "veto"). */
function wbChoiceBaseText(choice) {
  const code = upperCode(choice, 32);
  if (code === "CANCEL") return t("wbChoiceCancelBase");
  if (code === "RETURN") return t("wbChoiceReturnBase");
  if (code === "REPLAN") return t("wbChoiceReplanBase");
  if (code === "REQUEST_REVISION") return t("wbChoiceRequestRevisionBase");
  return wbChoiceText(choice);
}

function wbPhaseText(phase) {
  const code = upperCode(phase, 32) || "UNKNOWN";
  return phaseLabelFor(locale, code);
}

function formatWbDuration(totalSeconds) {
  const seconds = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  if (seconds < 60) return t("wbDurationSec", { s: seconds });
  if (seconds < 3600) {
    return t("wbDurationMinSec", { m: Math.floor(seconds / 60), s: seconds % 60 });
  }
  return t("wbDurationHourMin", {
    h: Math.floor(seconds / 3600),
    m: Math.floor((seconds % 3600) / 60),
  });
}

function wbFormatTime(value) {
  const raw = wbSingleLine(value, 64);
  if (!raw) return "—";
  return formatTime(raw) || raw;
}

function wbField(labelKey, value, attrs = {}) {
  const dd = el("dd", { attrs, text: value === undefined || value === null || value === "" ? "—" : String(value) });
  return el("div", { className: "ac-wb-field" }, [
    el("dt", { text: t(labelKey) }),
    dd,
  ]);
}

function wbBadge(text, tone = "idle", attrs = {}) {
  return el("span", {
    className: `ac-badge ac-badge-${tone}`,
    attrs: { "data-tone": tone, ...attrs },
    text,
  });
}

function wbPanelButton(label, action, attrs = {}, options = {}) {
  return el("button", {
    className: `ac-button${options.primary ? " ac-primary" : ""}${options.danger ? " ac-danger" : ""}${options.subtle ? " ac-subtle" : ""}`,
    attrs: {
      type: "button",
      "data-wb-action": action,
      ...attrs,
    },
    text: label,
  });
}

/** Human countdown text — one format everywhere, never raw seconds. */
function wbHumanDeadlineText(seconds) {
  const parts = humanCountdownParts(seconds);
  if (parts.kind === "expired") return t("wbDefaultExpired");
  if (parts.kind === "ltmin") return t("wbDeadlineLtMin");
  if (parts.kind === "minutes") return t("wbDeadlineMin", { count: String(parts.count) });
  if (parts.kind === "hours") return t("wbDeadlineHour", { count: String(parts.count) });
  return t("wbDefaultNoExpiry");
}

function wbHumanDeadlineFromMs(deadlineMs) {
  const parts = humanCountdownPartsFromDeadline(deadlineMs);
  if (parts.kind === "none") return t("wbDefaultNoExpiry");
  return wbHumanDeadlineText(parts.kind === "expired" ? 0 : parts.count * 60);
}

function wbCountdownNode(kind, deadlineMs, approvalId) {
  const now = Date.now();
  const deadline = Number(deadlineMs) || 0;
  const remaining = deadline > 0 ? Math.max(0, Math.ceil((deadline - now) / 1000)) : 0;
  const expired = Boolean(deadline && remaining <= 0);
  const attrs = { "data-wb-countdown": kind };
  if (deadline > 0) {
    attrs["data-wb-deadline"] = String(deadline);
    attrs["data-wb-remaining-seconds"] = String(remaining);
    if (approvalId) attrs["data-approval-id"] = approvalId;
    if (expired) attrs["data-wb-expired"] = "true";
  }
  return el("span", {
    className: "ac-wb-countdown",
    attrs,
    text: deadline > 0 ? wbHumanDeadlineText(remaining) : t("wbDefaultNoExpiry"),
  });
}

function wbFocusNode(id) {
  const node = byId(id);
  if (node && typeof node.focus === "function") {
    try {
      node.focus({ preventScroll: true });
    } catch {
      // Best-effort focus.
    }
  }
}

function stage3bNoticeText(notice) {
  if (!notice) return "";
  if (typeof notice === "string") return notice;
  const params = { ...(notice.params || {}) };
  if (notice.phaseRaw !== undefined) params.phase = wbPhaseText(notice.phaseRaw);
  return t(notice.key || "wbGoalNotice", params);
}

function stage3bErrorBox(id, titleKey, error) {
  if (!error) return null;
  const textValue = t(error.key || "wbErrorGeneric", error.params || {});
  return el("div", {
    className: "ac-wb-alert",
    id,
    attrs: { role: "alert", "data-code": error.code || "", "data-tone": "warning", tabindex: "-1" },
  }, [
    el("strong", { text: t(titleKey) }),
    el("span", { text: textValue }),
  ]);
}

function stage3bNoticeBox(id, textValue, attrs = {}) {
  if (!textValue) return null;
  return el("div", {
    className: "ac-wb-notice",
    id,
    attrs: { role: "status", "aria-live": "polite", tabindex: "-1", ...attrs },
    text: textValue,
  });
}

export {
  wbHumanDeadlineText, wbKindText, wbPhaseText, wbFormatTime, wbBadge, wbField,
  wbCountdownNode, wbChoiceText, wbStateText, wbPanelButton, wbFocusNode,
  stage3bNoticeBox, stage3bNoticeText, stage3bErrorBox, wbChoiceBaseText,
};
