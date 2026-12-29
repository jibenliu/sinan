/*
 * Pure scalar normalization helpers shared by the Goal wizard modules: text
 * normalization, JSON cloning, approval count clamping, plain-object checks
 * and requirement ref inference. No DOM, storage or network access.
 */

import {
  MAX_ACCEPTANCE_REFS,
  MAX_TEXT,
  MULTILINE_CONTROL_CHARS,
} from "./constants.js";

export function normalizeMultilineText(value) {
  if (typeof value !== "string") return "";
  return value.replace(/\r\n?/g, "\n");
}

export function hasForbiddenMultilineControl(value) {
  return typeof value === "string" && MULTILINE_CONTROL_CHARS.test(normalizeMultilineText(value));
}

export function clampText(value, limit = MAX_TEXT) {
  if (typeof value !== "string") return "";
  const cleaned = value
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "";
  return cleaned.length <= limit
    ? cleaned
    : `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

export function cloneJson(value) {
  if (value === undefined) return undefined;
  try {
    return JSON.parse(JSON.stringify(value));
  } catch {
    return null;
  }
}

export function clampRequiredApprovals(value) {
  const number = Number(value);
  return Number.isInteger(number) && number >= 1 && number <= 5 ? number : 1;
}

export function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

export function inferAcceptanceRefs(requirement) {
  if (typeof requirement !== "string") return [];
  const found = [];
  const pattern = /AC\d+/g;
  let match;
  while ((match = pattern.exec(requirement)) !== null) {
    const ref = match[0].toUpperCase();
    if (!found.includes(ref)) found.push(ref);
    if (found.length >= MAX_ACCEPTANCE_REFS) break;
  }
  return found;
}

export function inferSourceRefs(requirement) {
  const text = typeof requirement === "string" ? requirement : "";
  return [
    {
      ref: "requirement",
      locator: `chars:0-${text.length}`,
    },
  ];
}
