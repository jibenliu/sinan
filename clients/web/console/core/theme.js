/*
 * Theme preference and effective light/dark resolution. Pure helpers keep DOM
 * access in applyThemeToDocument so Node tests can exercise resolution.
 */

export const THEMES = Object.freeze(["light", "dark", "system"]);

export function normalizeTheme(value) {
  if (typeof value !== "string") return "";
  const lower = value.trim().toLowerCase();
  return THEMES.includes(lower) ? lower : "";
}

export function resolveThemePreference({ query = "", stored = "" } = {}) {
  return normalizeTheme(query) || normalizeTheme(stored) || "system";
}

export function systemTheme(systemPreference = "light") {
  const value = normalizeTheme(systemPreference);
  if (value === "dark") return "dark";
  if (value === "light") return "light";
  return "light";
}

export function effectiveTheme(preference, systemPreference = "light") {
  const normalized = normalizeTheme(preference) || "system";
  if (normalized === "system") return systemTheme(systemPreference);
  return normalized;
}

export function nextThemePreference(current) {
  const normalized = normalizeTheme(current) || "system";
  if (normalized === "system") return "light";
  if (normalized === "light") return "dark";
  return "system";
}

export function themeFromQuery(search) {
  try {
    const params = new URLSearchParams(
      typeof search === "string" ? search : ""
    );
    return normalizeTheme(params.get("theme") || "");
  } catch {
    return "";
  }
}

export function detectSystemTheme() {
  try {
    if (
      typeof globalThis.matchMedia === "function" &&
      globalThis.matchMedia("(prefers-color-scheme: dark)").matches
    ) {
      return "dark";
    }
  } catch {
    // Ignore media query failures; default to light.
  }
  return "light";
}

export function watchSystemTheme(callback) {
  try {
    if (typeof globalThis.matchMedia !== "function") return () => {};
    const media = globalThis.matchMedia("(prefers-color-scheme: dark)");
    if (!media || typeof media.addEventListener !== "function") return () => {};
    const listener = (event) => callback(event.matches ? "dark" : "light");
    media.addEventListener("change", listener);
    return () => media.removeEventListener("change", listener);
  } catch {
    return () => {};
  }
}

export function applyThemeToDocument(preference, systemPreference) {
  const resolved = effectiveTheme(preference, systemPreference);
  try {
    if (globalThis.document && globalThis.document.documentElement) {
      const root = globalThis.document.documentElement;
      root.dataset.theme = resolved;
      root.dataset.themePreference =
        normalizeTheme(preference) || "system";
      root.style.colorScheme = resolved;
    }
  } catch {
    // Theme application is best-effort; rendering remains usable.
  }
  return resolved;
}
