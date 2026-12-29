/*
 * Console string catalog (zh/en). Pure dictionary + helpers; DOM application
 * happens in main.js. Locale default: stored preference -> ?lang= override ->
 * browser language (zh* => zh, else en).
 *
 * The dictionaries are split into cohesive feature modules under ./i18n/:
 * en-*.js and zh-*.js hold the locale slices in original key order, and this
 * facade composes them into the frozen STRINGS map while keeping every public
 * helper unchanged.
 */

import { EN_SHELL } from "./i18n/en-shell.js";
import { EN_WIZARD } from "./i18n/en-wizard.js";
import { EN_WIZARD_SIMPLE } from "./i18n/en-wizard-simple.js";
import { EN_WIZARD_ADVANCED } from "./i18n/en-wizard-advanced.js";
import { EN_SOP_EVIDENCE } from "./i18n/en-sop-evidence.js";
import { EN_WORKBENCH_APPROVALS } from "./i18n/en-workbench-approvals.js";
import { EN_WORKBENCH_CONTEXT } from "./i18n/en-workbench-context.js";
import { EN_WORKBENCH_CONTROLS } from "./i18n/en-workbench-controls.js";
import { EN_REVIEW } from "./i18n/en-review.js";
import { EN_OVERVIEW } from "./i18n/en-overview.js";
import { EN_PALETTE } from "./i18n/en-palette.js";
import { EN_CONFIRMATIONS } from "./i18n/en-confirmations.js";
import { EN_SUMMARIES } from "./i18n/en-summaries.js";
import { ZH_SHELL } from "./i18n/zh-shell.js";
import { ZH_WIZARD } from "./i18n/zh-wizard.js";
import { ZH_WIZARD_SIMPLE } from "./i18n/zh-wizard-simple.js";
import { ZH_WIZARD_ADVANCED } from "./i18n/zh-wizard-advanced.js";
import { ZH_SOP_EVIDENCE } from "./i18n/zh-sop-evidence.js";
import { ZH_WORKBENCH_APPROVALS } from "./i18n/zh-workbench-approvals.js";
import { ZH_WORKBENCH_CONTEXT } from "./i18n/zh-workbench-context.js";
import { ZH_WORKBENCH_CONTROLS } from "./i18n/zh-workbench-controls.js";
import { ZH_REVIEW } from "./i18n/zh-review.js";
import { ZH_OVERVIEW } from "./i18n/zh-overview.js";
import { ZH_PALETTE } from "./i18n/zh-palette.js";
import { ZH_CONFIRMATIONS } from "./i18n/zh-confirmations.js";
import { ZH_SUMMARIES } from "./i18n/zh-summaries.js";

export const LOCALES = Object.freeze(["zh", "en"]);
export const STRINGS = Object.freeze({
  en: {
    ...EN_SHELL,
    ...EN_WIZARD,
    ...EN_WIZARD_SIMPLE,
    ...EN_WIZARD_ADVANCED,
    ...EN_SOP_EVIDENCE,
    ...EN_WORKBENCH_APPROVALS,
    ...EN_WORKBENCH_CONTEXT,
    ...EN_WORKBENCH_CONTROLS,
    ...EN_REVIEW,
    ...EN_OVERVIEW,
    ...EN_PALETTE,
    ...EN_CONFIRMATIONS,
    ...EN_SUMMARIES,
  },
  zh: {
    ...ZH_SHELL,
    ...ZH_WIZARD,
    ...ZH_WIZARD_SIMPLE,
    ...ZH_WIZARD_ADVANCED,
    ...ZH_SOP_EVIDENCE,
    ...ZH_WORKBENCH_APPROVALS,
    ...ZH_WORKBENCH_CONTEXT,
    ...ZH_WORKBENCH_CONTROLS,
    ...ZH_REVIEW,
    ...ZH_OVERVIEW,
    ...ZH_PALETTE,
    ...ZH_CONFIRMATIONS,
    ...ZH_SUMMARIES,
  },
});

export function normalizeLocale(value) {
  if (typeof value !== "string") return "";
  const lower = value.trim().toLowerCase();
  if (lower === "zh" || lower.startsWith("zh-") || lower === "zh_cn" || lower === "zh-cn") {
    return "zh";
  }
  if (lower === "en" || lower.startsWith("en-") || lower === "en_us" || lower === "en-us") {
    return "en";
  }
  return "";
}

export function resolveLocale({ query = "", stored = "", browser = "" } = {}) {
  return (
    normalizeLocale(query) ||
    normalizeLocale(stored) ||
    normalizeLocale(browser) ||
    "en"
  );
}

// The console keeps one live translator; remember the locale of the most
// recently created translator so data-driven profile templates can pick their
// localized text without threading locale through every wizard callback.
let currentLocale = "en";

export function activeLocale() {
  return currentLocale;
}

export function createTranslator(locale) {
  const resolved = normalizeLocale(locale) || "en";
  currentLocale = resolved;
  const dictionary = STRINGS[resolved] || STRINGS.en;
  const fallback = STRINGS.en;
  return function t(key, params = {}) {
    const template =
      typeof dictionary[key] === "string"
        ? dictionary[key]
        : typeof fallback[key] === "string"
          ? fallback[key]
          : key;
    return template.replace(/\{(\w+)\}/g, (match, name) =>
      params[name] === undefined || params[name] === null
        ? match
        : String(params[name])
    );
  };
}

export function phaseLabel(t, phase) {
  const key = typeof phase === "string" ? phase : "";
  const labels = (t && t.phaseLabels) || {};
  return labels[key] || (STRINGS.en.phaseLabels[key] ?? key ?? "unknown");
}

export function phaseLabelFor(locale, phase) {
  const resolved = normalizeLocale(locale) || "en";
  const labels = (STRINGS[resolved] && STRINGS[resolved].phaseLabels) || {};
  return labels[phase] || STRINGS.en.phaseLabels[phase] || phase || "unknown";
}

export function groupLabelFor(locale, group) {
  const resolved = normalizeLocale(locale) || "en";
  const labels = (STRINGS[resolved] && STRINGS[resolved].groupLabels) || {};
  return labels[group] || STRINGS.en.groupLabels[group] || group;
}

export function localeFromQuery(search) {
  try {
    const params = new URLSearchParams(
      typeof search === "string" ? search : ""
    );
    return normalizeLocale(params.get("lang") || "");
  } catch {
    return "";
  }
}
