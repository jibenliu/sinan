import { el } from "../core/dom.js";

// Text and badge helpers shared by the two views.
export function safeMessage(error, fallback = "") {
  if (!error) return fallback;
  if (typeof error === "string") return error;
  return typeof error.message === "string" ? error.message : fallback;
}

export function cleanTextLocal(value, limit = 600) {
  if (typeof value !== "string") return "";
  const cleaned = value.replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim();
  return cleaned.length <= limit ? cleaned : `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

export function listText(items) {
  return (Array.isArray(items) ? items : [])
    .map((item) => (typeof item === "string" ? item.trim() : ""))
    .filter(Boolean)
    .join(", ");
}

export function splitListText(value) {
  return String(value || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean)
    .slice(0, 16);
}

export function badge(text, tone = "idle", extra = {}) {
  return el("span", {
    className: `ac-badge ac-badge-${tone}`,
    attrs: { "data-tone": tone },
    text,
    dataset: extra,
  });
}
