import { byId } from "../core/dom.js";
import { cleanText } from "../core/format.js";
import { normalizeLocale, resolveLocale } from "../core/i18n.js";
import * as prefs from "../core/prefs.js";
import {
  applyThemeToDocument, normalizeTheme, nextThemePreference, detectSystemTheme,
  resolveThemePreference,
} from "../core/theme.js";
import { safeErrorText } from "./dom.js";
import { t, useLocale, applyDocumentLanguage, applyTranslations } from "./language.js";
import { roleApprover } from "./session.js";
import { setQueryValues } from "./url.js";

export function createPreferences({
  state, bridge, setNotice, refreshStateFromBridge, updateChrome, renderView, buildTopbar,
  updateWorkspace, configureScheduler, refreshCycle, scheduleTitlesForView,
}) {
  function applyTheme() {
    applyThemeToDocument(state.themePref, state.systemTheme);
  }

  async function applyDevActor() {
    if (!bridge || state.identity.mode !== "dev") return;
    const input = byId("consoleActor");
    const next = cleanText(input ? input.value : "", 128);
    if (!next) {
      setNotice(t("errorGeneric"), "error");
      return;
    }
    const result = await bridge.setActor(next);
    if (!result || result.ok === false) {
      setNotice(t("errorGeneric"), "error");
      return;
    }
    state.actor = result.actor || next;
    loadPreferencesForScope();
    refreshStateFromBridge();
    updateChrome();
    renderView({ force: true });
    const notice = byId("consoleSettingsNotice");
    if (notice) notice.textContent = t("settingsActorApplied");
  }

  function setLanguage(locale) {
    const normalized = normalizeLocale(locale) || "en";
    if (normalized === state.locale) return;
    state.locale = normalized;
    state.langOverride = "";
    try {
      prefs.setPref(state.actor, state.project, "locale", normalized);
    } catch {
      // Storage is optional.
    }
    useLocale(state.locale);
    applyDocumentLanguage();
    setQueryValues({ lang: normalized });
    applyTranslations(document);
    // Rebuild the topbar/profile menu so its static labels follow the locale.
    const oldTopbar = byId("consoleTopbar");
    if (oldTopbar && oldTopbar.parentNode) oldTopbar.replaceWith(buildTopbar());
    updateChrome();
    renderView({ force: true });
    if (state.workspace || state.createMode) updateWorkspace({ force: true });
  }

  function toggleLanguage() {
    setLanguage(state.locale === "zh" ? "en" : "zh");
  }

  function setThemePreference(preference) {
    const normalized = normalizeTheme(preference) || "system";
    state.themePref = normalized;
    state.themeOverride = "";
    try {
      prefs.setPref(state.actor, state.project, "theme", normalized);
    } catch {
      // Storage is optional.
    }
    applyTheme();
    setQueryValues({ theme: normalized });
    updateChrome();
    if (state.view === "settings" && !state.workspace && !state.createMode) {
      renderView({ force: true });
    }
  }

  function toggleTheme() {
    setThemePreference(nextThemePreference(state.themePref));
  }

  async function setAutoRefresh(enabled) {
    state.autoRefresh = enabled === true;
    try {
      prefs.setPref(state.actor, state.project, "autoRefresh", state.autoRefresh);
    } catch {
      // Storage is optional.
    }
    configureScheduler();
    updateChrome();
    if (state.view === "settings" && !state.workspace && !state.createMode) {
      renderView({ force: true });
    }
    if (state.autoRefresh) refreshCycle({ silent: true });
  }

  async function setApproverQueue(enabled) {
    state.approverQueue = enabled === true;
    try {
      prefs.setPref(state.actor, state.project, "approverQueue", state.approverQueue);
    } catch {
      // Storage is optional.
    }
    state.loadingTasks = true;
    updateChrome();
    renderView({ force: true });
    try {
      if (state.approverQueue) await bridge.loadApproverQueue(state.project);
      else await bridge.loadMyTasks();
    } catch (error) {
      setNotice(safeErrorText(error), "error");
    }
    refreshStateFromBridge();
    updateChrome();
    renderView({ force: true });
    scheduleTitlesForView();
  }

  async function toggleApproverQueue() {
    await setApproverQueue(!state.approverQueue);
  }

  function clearPreferences() {
    const result = prefs.clearAll();
    state.langOverride = "";
    state.themeOverride = "";
    state.locale = resolveLocale({
      browser: (globalThis.navigator && globalThis.navigator.language) || "",
    });
    state.themePref = "system";
    state.systemTheme = detectSystemTheme();
    state.autoRefresh = true;
    state.approverQueue = roleApprover(state.identity);
    state.storageAvailable = result.ok !== false;
    useLocale(state.locale);
    applyDocumentLanguage();
    applyTheme();
    setQueryValues({ lang: state.locale, theme: state.themePref });
    configureScheduler();
    updateChrome();
    renderView({ force: true });
    if (state.workspace || state.createMode) updateWorkspace({ force: true });
    if (state.approverQueue) {
      bridge.loadApproverQueue(state.project).then(() => {
        refreshStateFromBridge();
        updateChrome();
        renderView({ force: true });
      }).catch(() => {});
    } else {
      bridge.loadMyTasks().then(() => {
        refreshStateFromBridge();
        updateChrome();
        renderView({ force: true });
      }).catch(() => {});
    }
    const notice = byId("consoleSettingsNotice");
    if (notice) {
      notice.textContent = result.ok === false ? t("settingsStorageDisabled") : t("settingsCleared");
      notice.dataset.tone = result.ok === false ? "error" : "";
    }
    setNotice(result.ok === false ? t("settingsStorageDisabled") : t("settingsCleared"));
  }

  /* Preferences / scheduler / refresh -------------------------------------- */

  function loadPreferencesForScope() {
    const actor = state.actor || (bridge ? bridge.getActor() || "" : "");
    const project = state.project || "P9";
    const storedLang = prefs.getPref(actor, project, "locale");
    const storedTheme = prefs.getPref(actor, project, "theme");
    state.locale = resolveLocale({
      query: state.langOverride,
      stored: storedLang || "",
      browser: (globalThis.navigator && globalThis.navigator.language) || "",
    });
    state.themePref = resolveThemePreference({
      query: state.themeOverride,
      stored: storedTheme || "",
    });
    const storedAuto = prefs.getPref(actor, project, "autoRefresh");
    state.autoRefresh = storedAuto === null ? true : storedAuto === true;
    useLocale(state.locale);
    applyDocumentLanguage();
    applyTheme();
  }

  return {
    toggleTheme, toggleLanguage, setLanguage, setThemePreference, toggleApproverQueue,
    applyDevActor, clearPreferences, setAutoRefresh, setApproverQueue, applyTheme,
    loadPreferencesForScope,
  };
}
