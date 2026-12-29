// The active translator is a live import. Switching language also updates existing callbacks.

import { setText } from "../core/dom.js";
import { createTranslator } from "../core/i18n.js";

let locale = "en";

let t = createTranslator("en");

function useLocale(language) {
  locale = language;
  t = createTranslator(language);
}

function applyDocumentLanguage() {
  try {
    if (document.documentElement) document.documentElement.lang = locale;
    if (document.title) document.title = t("consoleTitle");
  } catch {
    // Ignore document access failures.
  }
}

function applyTranslations(root = document) {
  if (!root || typeof root.querySelectorAll !== "function") return;
  for (const node of root.querySelectorAll("[data-i18n]")) {
    const key = node.getAttribute("data-i18n");
    if (key) setText(node, t(key));
  }
  for (const node of root.querySelectorAll("[data-i18n-aria]")) {
    const key = node.getAttribute("data-i18n-aria");
    if (key) node.setAttribute("aria-label", t(key));
  }
  for (const node of root.querySelectorAll("[data-i18n-title]")) {
    const key = node.getAttribute("data-i18n-title");
    if (key) node.setAttribute("title", t(key));
  }
  for (const node of root.querySelectorAll("[data-i18n-placeholder]")) {
    const key = node.getAttribute("data-i18n-placeholder");
    if (key) node.setAttribute("placeholder", t(key));
  }
}

export { t, locale, applyTranslations, useLocale, applyDocumentLanguage };
