/*
 * Stage 3B shared pure helpers: text normalization, cloning and the stable
 * FNV-1a text hash used by request idempotency keys.
 *
 * Pure (no DOM/network/storage); moved verbatim from stage3b.js.
 */

export const SOURCE_REF_KEYS = new Set(["ref", "locator"]);
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
export const MULTILINE_CONTROL_CHARS = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/;

export const upper = (value, max = 64) => {
  const text = typeof value === "string" ? value.trim() : "";
  return text ? text.slice(0, max).toUpperCase() : "";
};
export const text = (value, max = 300) => {
  if (value === null || value === undefined) return "";
  return String(value).replace(/\s+/g, " ").trim().slice(0, max);
};
export const clone = (value) => {
  try {
    return JSON.parse(JSON.stringify(value));
  } catch {
    return null;
  }
};

export function hashText(input) {
  const value = String(input ?? "");
  let hash = 2166136261;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0).toString(16).padStart(8, "0");
}
