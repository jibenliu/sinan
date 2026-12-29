import { approvalQueueBadgeState } from "../core/control.js";
import { byId, clear, el } from "../core/dom.js";
import { cleanText, groupTasks, needsYouTaskIds } from "../core/format.js";
import { normalizeTheme, effectiveTheme } from "../core/theme.js";
import { t, locale } from "./language.js";
import { VIEW_ALIASES } from "./url.js";

function renderLegacyBanner() {
  const banner = byId("consoleLegacyBanner");
  if (!banner) return;
  banner.hidden = false;
  banner.setAttribute("role", "region");
  banner.setAttribute("aria-label", t("legacyBannerTitle"));
  clear(banner);
  let backUrl = "/";
  try {
    const params = new URLSearchParams(globalThis.location.search || "");
    params.delete("legacy");
    const query = params.toString();
    backUrl = `/${query ? `?${query}` : ""}`;
  } catch {
    backUrl = "/";
  }
  banner.append(
    el("div", { className: "ac-legacy-banner-copy" }, [
      el("strong", { text: t("legacyBannerTitle") }),
      el("span", { text: `${t("legacyBannerBody")} ${t("legacyBannerHint")}` }),
    ]),
    el("a", { attrs: { href: backUrl }, text: t("legacyBannerBack") })
  );
}

/* Chrome updates --------------------------------------------------------- */

function closeProfileMenu() {
  const menu = byId("consoleProfileMenu");
  if (menu && menu.open) menu.open = false;
}

export { closeProfileMenu, renderLegacyBanner };

export function createChrome({
  readView, stage4State, updateStage4OfflineBanner, paletteDataSignature,
  renderPaletteResults, renderNeedsDock, bridge,
}) {
  function updateChrome() {
    const state = readView();
    const identity = state.identity || {};
    const actor = state.actor || "";
    const modeText =
      identity.mode === "trusted-header"
        ? t("identityTrusted")
        : identity.mode === "dev"
          ? t("identityDev")
          : t("identityUnknown");
    const identityEl = byId("consoleIdentity");
    if (identityEl) {
      const roles = Array.isArray(identity.roles) ? identity.roles : [];
      const rolePart = roles.length ? roles.join(", ") : t("rolesNone");
      const text = `${cleanText(actor || "—", 48)} · ${modeText} · ${cleanText(rolePart, 64)}`;
      if (identityEl.textContent !== text) identityEl.textContent = text;
      identityEl.dataset.mode = identity.mode || "";
      identityEl.dataset.rolesSource = identity.rolesSource || "none";
      identityEl.title = `${t("identityLabel")}: ${modeText} · ${t("actorLabel")}: ${
        actor || "—"
      } · ${t("rolesLabel")}: ${rolePart} · ${t("projectsLabel")}: ${
        Array.isArray(identity.projects) && identity.projects.length
          ? identity.projects.join(", ")
          : t("projectsNone")
      }`;
    }
    const pendingEl = byId("consolePendingIndicator");
    if (pendingEl) {
      const count = state.needsRows.length;
      const overviewUnavailable = Boolean(
        count === 0 && state.overview && state.overview.error && !state.overview.data
      );
      const text = overviewUnavailable
        ? t("pendingIndicatorUnavailable")
        : count
          ? t("pendingIndicator", { count })
          : t("pendingIndicatorNone");
      if (pendingEl.textContent !== text) pendingEl.textContent = text;
      pendingEl.dataset.count = String(count);
      pendingEl.dataset.unavailable = overviewUnavailable ? "true" : "false";
      pendingEl.setAttribute("aria-label", text);
      pendingEl.setAttribute("aria-expanded", stage4State().dock.open ? "true" : "false");
    }
    updateStage4OfflineBanner();
    if (stage4State().palette.open && stage4State().palette.dataSig !== paletteDataSignature()) {
      renderPaletteResults({ keepActive: true });
    }
    if (stage4State().dock.open) renderNeedsDock();
    const projectInput = byId("consoleProject");
    if (projectInput) {
      if (document.activeElement !== projectInput && projectInput.value !== state.project) {
        projectInput.value = state.project;
      }
      projectInput.setAttribute("aria-label", t("projectInputAria"));
    }
    const langToggle = byId("consoleLangToggle");
    if (langToggle) {
      langToggle.textContent = t("languageToggle");
      langToggle.setAttribute(
        "aria-label",
        `${t("languageToggle")} — ${t("languageToggleAria")}`
      );
      langToggle.dataset.lang = locale;
    }
    const themeToggle = byId("consoleThemeToggle");
    if (themeToggle) {
      const pref = normalizeTheme(state.themePref) || "system";
      const label =
        pref === "light"
          ? t("themeToggleLight")
          : pref === "dark"
            ? t("themeToggleDark")
            : t("themeToggleSystem");
      const icon = themeToggle.querySelector("[data-theme-icon]");
      const labelNode = themeToggle.querySelector("[data-theme-label]");
      const effective = effectiveTheme(pref, state.systemTheme);
      if (icon) icon.textContent = effective === "dark" ? "☾" : "☀";
      if (labelNode) labelNode.textContent = label;
      themeToggle.setAttribute("aria-label", `${label} — ${t("themeToggleAria")}`);
      themeToggle.dataset.themePreference = pref;
      themeToggle.dataset.theme = effective;
    }
    const refresh = byId("consoleRefresh");
    if (refresh) {
      refresh.disabled = state.refreshing === true;
      refresh.setAttribute("aria-busy", state.refreshing ? "true" : "false");
      refresh.setAttribute("aria-label", `${t("refresh")} — ${t("refreshAria")}`);
    }
    // Stage 8 shell: sidebar only outside the workspace; "New task" only in list
    // views (never competes with the approval primary); needs count exists once
    // (topbar "Needs you (N)"); actor/profile summary stays compact.
    const sidebar = byId("consoleSidebar");
    if (sidebar) sidebar.hidden = Boolean(state.workspace || state.createMode);
    const newTaskButton = byId("consoleNewTask");
    if (newTaskButton) {
      const listOnly = !state.workspace && !state.createMode;
      newTaskButton.hidden = !listOnly;
      newTaskButton.classList.toggle("ac-primary", listOnly);
    }
    // Stage 16: approval-queue badge from real overview/queue facts, honest for
    // 0/loading/unavailable/offline/stale; the numeric count only appears when
    // the loaded overview data actually supports it.
    const topbarNeeds = byId("consoleTopbarNeeds");
    const topbarNeedsCount = byId("consoleNeedsCount");
    const needsBadge = approvalQueueBadgeState({
      overview: state.overview,
      needsRows: state.needsRows,
      loadingOverview: state.loadingOverview,
      connection: state.connection,
    });
    const hasBadgeCount = ["ok", "empty", "stale"].includes(needsBadge.state);
    const badgeText = hasBadgeCount
      ? String(needsBadge.count)
      : needsBadge.state === "loading"
        ? "…"
        : "—";
    let badgeAria = "";
    if (needsBadge.state === "stale") badgeAria = t("needsBadgeStale", { count: String(needsBadge.count) });
    else if (needsBadge.state === "loading") badgeAria = t("needsBadgeLoading");
    else if (needsBadge.state === "unavailable") badgeAria = t("needsBadgeUnavailable");
    else if (needsBadge.state === "offline") badgeAria = t("needsBadgeOffline");
    else if (needsBadge.queueTotal > needsBadge.count) badgeAria = t("needsBadgeAriaGap", { count: String(needsBadge.count), total: String(needsBadge.queueTotal) });
    else badgeAria = t("needsBadgeAria", { count: String(needsBadge.count) });
    if (topbarNeedsCount) {
      topbarNeedsCount.textContent = badgeText;
      topbarNeedsCount.dataset.countState = needsBadge.state;
    }
    if (topbarNeeds) {
      topbarNeeds.setAttribute("aria-label", badgeAria);
      topbarNeeds.setAttribute("title", badgeAria);
      topbarNeeds.dataset.count = hasBadgeCount ? String(needsBadge.count) : "";
      topbarNeeds.dataset.queueTotal = String(needsBadge.queueTotal);
      topbarNeeds.dataset.countState = needsBadge.state;
    }
    const profileName = byId("consoleProfileName");
    if (profileName) profileName.textContent = cleanText(actor || "—", 28) || "—";
    const profileAvatar = byId("consoleProfileAvatar");
    if (profileAvatar) profileAvatar.textContent = String((actor || "?").trim().charAt(0) || "?").toUpperCase();
    const profileSummary = byId("consoleProfileMenuButton");
    if (profileSummary) profileSummary.setAttribute("title", `${t("menuWorkspace")} — ${actor || "—"}`);
    for (const button of document.querySelectorAll("[data-lang-choice]")) {
      button.setAttribute("aria-pressed", button.getAttribute("data-lang-choice") === locale ? "true" : "false");
    }
    for (const button of document.querySelectorAll("[data-theme-choice]")) {
      button.setAttribute("aria-pressed", button.getAttribute("data-theme-choice") === state.themePref ? "true" : "false");
    }
    const skipLink = byId("consoleSkipLink");
    if (skipLink) {
      skipLink.setAttribute("href", state.workspace ? "#consoleWorkspace" : "#consoleMain");
    }
    const activeView = state.view;
    for (const button of document.querySelectorAll("[data-nav]")) {
      const view = button.getAttribute("data-nav");
      if (button.closest && button.closest("#consoleMobileNav")) continue;
      const normalized = VIEW_ALIASES[view] || view;
      if (normalized === activeView && !state.workspace && !state.createMode) {
        button.setAttribute("aria-current", "page");
      } else {
        button.removeAttribute("aria-current");
      }
    }
    for (const mobile of document.querySelectorAll("#consoleMobileNav [data-nav]")) {
      const view = mobile.getAttribute("data-nav");
      const normalized = VIEW_ALIASES[view] || view;
      if (normalized === activeView && !state.workspace && !state.createMode) {
        mobile.setAttribute("aria-current", "page");
      } else {
        mobile.removeAttribute("aria-current");
      }
    }
    const counts = {
      needs: state.needsRows.length,
      progress: groupTasks(state.tasks, {
        needsYouTaskIds: needsYouTaskIds(state.needsRows),
      }).progress.length,
      done: groupTasks(state.tasks, {
        needsYouTaskIds: needsYouTaskIds(state.needsRows),
      }).done.length,
    };
    for (const node of document.querySelectorAll("[data-nav-count]")) {
      const view = node.getAttribute("data-nav-count");
      const count = counts[view] || 0;
      node.textContent = String(count);
      node.hidden = count <= 0;
    }
    let legacyUrl = "/?legacy=1";
    if (bridge) {
      if (state.workspace) {
        legacyUrl = bridge.legacyUrl();
      } else {
        const params = new URLSearchParams();
        params.set("legacy", "1");
        if (state.project) params.set("project", state.project);
        const loc = globalThis.location || {};
        legacyUrl = `${loc.pathname || "/"}?${params.toString()}`;
      }
    }
    for (const link of [byId("consoleLegacyLink"), byId("consoleWorkspaceLegacyLink")]) {
      if (link) link.setAttribute("href", legacyUrl);
    }
    const status = byId("consoleStatus");
    if (status) {
      const pending = state.needsRows.length;
      const message = pending
        ? t("pendingIndicator", { count: pending })
        : t("pendingIndicatorNone");
      if (status.textContent !== message) status.textContent = message;
    }
    updateNotice();
  }

  let noticeText = "";
  let noticeTone = "";

  function updateNotice() {
    const state = readView();
    const notice = byId("consoleNotice");
    if (!notice) return;
    const messages = [];
    if (state.connection === "offline" && state.overview.data) {
      messages.push({ tone: "warning", text: t("offlineBanner") });
    } else if (state.connection === "offline") {
      messages.push({ tone: "warning", text: t("offlineBannerNoData") });
    }
    if (noticeText) {
      messages.push({ tone: noticeTone || "info", text: noticeText });
    }
    if (!messages.length) {
      notice.hidden = true;
      clear(notice);
      return;
    }
    notice.hidden = false;
    notice.replaceChildren(
      ...messages.map((entry) =>
        el("p", {
          className: "ac-banner-body",
          attrs: { "data-tone": entry.tone },
          text: entry.text,
        })
      )
    );
    notice.dataset.tone = messages[0].tone;
  }

  function setNotice(message, tone = "info") {
    noticeText = message || "";
    noticeTone = tone;
    updateNotice();
  }

  function clearNotice() {
    noticeText = "";
    noticeTone = "";
    updateNotice();
  }

  return { updateChrome, setNotice };
}
