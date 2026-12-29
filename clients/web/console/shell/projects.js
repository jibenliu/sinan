/*
 * Generic project switcher + local Host project onboarding.
 *
 * The switcher lists projects from the coordinator and owns panel state and
 * refresh. Adding a project is a Host-local operation handled by the modal in
 * projects/modal.js: the web server bridges to the local Host Admin API, the
 * browser chooses a directory and an explicit project profile, and no host
 * path is ever sent to the coordinator.
 */

import { clear, el } from "../core/dom.js";
import {
  normalizeHostCapabilities,
  normalizeProjectList,
  withRefreshAccess,
} from "../core/projects.js";
import { safeErrorText } from "./dom.js";
import { t } from "./language.js";
import { createProjectModal } from "./projects/modal.js";
import { kindLabel } from "./projects/helpers.js";

function containsText(value, needle) {
  try {
    return Boolean(value && typeof value.contains === "function" && value.contains(needle));
  } catch {
    return false;
  }
}

export function createProjectManager({
  bridge,
  readState,
  onSelectProject,
  setNotice,
}) {
  let projects = [];
  let listStatus = "idle";
  let listError = "";
  let capabilities = normalizeHostCapabilities(null);
  let capabilitiesStatus = "idle";
  let panelOpen = false;
  let switcherRoot = null;
  let switcherButton = null;
  let switcherName = null;
  let switcherDot = null;
  let switcherPanel = null;
  let refreshSeq = 0;
  let documentListenersBound = false;

  function currentProjectId() {
    const state = readState ? readState() : null;
    return state && typeof state.project === "string" ? state.project : "";
  }

  function currentProject() {
    const id = currentProjectId();
    return projects.find((item) => item.projectId === id) || null;
  }

  function notice(message, tone = "info") {
    if (typeof setNotice === "function") setNotice(message, tone);
  }

  async function ensureAddCapabilities() {
    if (capabilitiesStatus !== "ready" || !capabilities.available) {
      await refresh();
    }
    return capabilities;
  }

  const modal = createProjectModal({
    bridge,
    refresh,
    onSelectProject,
    closePanel,
    notice,
    ensureCapabilities: ensureAddCapabilities,
    getSwitcherButton: () => switcherButton,
  });

  function openAddModal() {
    return modal.openAddModal();
  }

  function projectName(project) {
    if (project.displayName && project.displayName !== project.projectId) return project.displayName;
    return project.sourceLabel || t("projectUnnamed");
  }

  function updateButton() {
    if (!switcherButton || !switcherName) return;
    const project = currentProject();
    const label = project ? projectName(project) : "";
    switcherName.textContent = label || t("projectSelect");
    const online = Boolean(project && (project.workerOnline || project.onlineNodeCount > 0));
    if (switcherDot) {
      switcherDot.dataset.state = online ? "online" : "offline";
      switcherDot.textContent = online ? "●" : "○";
    }
    switcherButton.setAttribute(
      "aria-label",
      t("projectSwitcherButtonAria", { project: label || t("projectSelect") })
    );
    switcherButton.setAttribute("aria-expanded", panelOpen ? "true" : "false");
  }

  function closePanel() {
    panelOpen = false;
    if (switcherPanel) switcherPanel.hidden = true;
    updateButton();
  }

  function openPanel() {
    panelOpen = true;
    if (switcherPanel) switcherPanel.hidden = false;
    renderPanel();
    updateButton();
    void refresh();
  }

  function projectItemNode(project) {
    const selected = project.projectId === currentProjectId();
    const onlineCount = project.onlineNodeCount;
    const totalCount = project.nodeCount;
    const name = projectName(project);
    const source = project.sourceLabel !== name ? project.sourceLabel : "";
    const meta = [source, project.hostLabel !== capabilities.hostLabel ? project.hostLabel : ""].filter(Boolean).join(" · ");
    const statusText = totalCount > 1
      ? t("projectNodeSummary", { online: String(onlineCount), total: String(totalCount) })
      : t(onlineCount > 0 ? "projectStatusOnline" : "projectStatusOffline");
    const button = el(
      "button",
      {
        className: `ac-project-item${selected ? " ac-project-item-current" : ""}`,
        id: `consoleProjectItem-${project.projectId}`,
        attrs: {
          type: "button",
          "aria-current": selected ? "true" : "false",
          "data-project-choice": project.projectId,
          title: t("projectSwitchAria", { project: name }),
        },
        on: {
          click: () => {
            closePanel();
            if (typeof onSelectProject === "function") {
              void onSelectProject(project.projectId);
            }
          },
        },
      },
      [
        el("span", { className: "ac-project-item-name", text: name }),
        el("span", { className: "ac-project-item-meta" }, [
          el("span", {
            className: "ac-project-kind",
            attrs: { "data-kind": project.kind },
            text: kindLabel(project.kind),
          }),
          meta ? el("span", { className: "ac-project-item-source", text: meta }) : null,
          !project.registered
            ? el("span", { className: "ac-project-item-note", text: t("projectCurrentOnly") })
            : el("span", {
                className: `ac-project-item-status ac-project-item-status-${onlineCount > 0 ? "online" : "offline"}`,
                attrs: { "data-project-status": onlineCount > 0 ? "online" : "offline" },
                text: statusText,
              }),
        ]),
      ]
    );
    return el("div", { className: "ac-project-row", attrs: { role: "listitem" } }, [
      button,
      project.canRefreshCode && capabilitiesStatus === "ready" ? el("button", {
        className: "ac-button ac-subtle",
        attrs: {
          type: "button", "data-project-refresh": project.projectId,
          "aria-label": t(project.hasBuiltInChecks ? "projectRefreshAria" : "projectAddChecksAria", { project: name }),
        },
        text: t(project.hasBuiltInChecks ? "projectRefresh" : "projectAddChecks"),
        on: { click: () => {
          if (panelOpen && projects.includes(project) && capabilitiesStatus === "ready") {
            void modal.openRefreshModal({ projectId: project.projectId, displayName: name });
          }
        } },
      }) : null,
      project.canConfigureOutput && capabilitiesStatus === "ready" ? el("button", {
        className: "ac-button ac-subtle",
        attrs: {
          type: "button",
          "data-project-output": project.projectId,
          "aria-label": t("projectOutputAria", { project: name }),
        },
        text: t("projectOutput"),
        on: { click: () => {
          if (panelOpen && projects.includes(project) && capabilitiesStatus === "ready") {
            void modal.openOutputModal({ ...project, displayName: name });
          }
        } },
      }) : null,
      project.canConfigureTestSetup && capabilitiesStatus === "ready" ? el("button", {
        className: "ac-button ac-subtle",
        attrs: {
          type: "button",
          "data-project-test-setup": project.projectId,
          "aria-label": t("projectTestSetupAria", { project: name }),
        },
        text: t("projectTestSetupButton"),
        on: { click: () => {
          if (panelOpen && projects.includes(project) && capabilitiesStatus === "ready") {
            void modal.openTestSetupModal({ ...project, displayName: name });
          }
        } },
      }) : null,
      project.canResetProfile && capabilitiesStatus === "ready" ? (() => {
        const resetLabel = t(project.profileResetKind === "remove-tests"
          ? "projectRemoveTests"
          : "projectUseWorkspace");
        return el("button", {
          className: "ac-button ac-subtle",
          attrs: {
            type: "button",
            "data-project-reset-profile": project.projectId,
            "aria-label": t("projectResetAria", { action: resetLabel, project: name }),
          },
          text: resetLabel,
          on: { click: () => {
            if (panelOpen && projects.includes(project) && capabilitiesStatus === "ready") {
              void modal.openResetModal({ ...project, displayName: name });
            }
          } },
        });
      })() : null,
    ]);
  }

  function renderPanel() {
    if (!switcherPanel) return;
    clear(switcherPanel);
    const header = el("div", { className: "ac-project-panel-head" }, [
      el("span", { className: "ac-project-panel-title", text: t("projectSwitcherTitle") }),
      el(
        "button",
        {
          className: "ac-project-icon-button",
          id: "consoleProjectsRefresh",
          attrs: { type: "button", "aria-label": t("projectSwitcherRefresh"), title: t("projectSwitcherRefresh") },
          text: "⟳",
          on: { click: () => { void refresh(); } },
        }
      ),
    ]);
    switcherPanel.append(header);
    if (listStatus === "loading" && !projects.length) {
      switcherPanel.append(
        el("p", { className: "ac-project-panel-note", attrs: { role: "status" }, text: t("projectSwitcherLoading") })
      );
    }
    if (listStatus === "error") {
      switcherPanel.append(
        el("div", { className: "ac-project-panel-error", attrs: { role: "alert" } }, [
          el("span", { text: `${t("projectSwitcherError")} ${listError || ""}`.trim() }),
          el("button", {
            className: "ac-button ac-subtle",
            attrs: { type: "button" },
            text: t("retry"),
            on: { click: () => { void refresh(); } },
          }),
        ])
      );
    }
    const visible = [...projects];
    const currentId = currentProjectId();
    if (currentId && !visible.some((item) => item.projectId === currentId)) {
      const fallback = {
        projectId: currentId,
        displayName: currentId,
        kind: "unknown",
        registered: false,
        sourceLabel: "",
        hostLabel: "",
        workerOnline: false,
        workerNodeId: null,
        nodeCount: 0,
        onlineNodeCount: 0,
      };
      visible.unshift(fallback);
    }
    if (visible.length) {
      const list = el("div", {
        className: "ac-project-list",
        id: "consoleProjectList",
        attrs: { role: "list", "aria-label": t("projectSwitcherTitle") },
      });
      for (const project of visible) {
        list.append(projectItemNode(project));
      }
      switcherPanel.append(list);
    } else if (listStatus !== "loading" && listStatus !== "error") {
      switcherPanel.append(
        el("div", { className: "ac-project-panel-empty" }, [
          el("p", { text: t("projectSwitcherEmpty") }),
          el("p", { className: "ac-hint", text: t("projectSwitcherEmptyHint") }),
        ])
      );
    }
    const addDisabled =
      capabilitiesStatus === "loading" ||
      !capabilities.available ||
      !capabilities.canAddProject;
    const addHint =
      capabilitiesStatus === "loading"
        ? t("projectCapabilitiesLoading")
        : !capabilities.available
          ? t("projectAddUnavailable")
          : "";
    const footer = el("div", { className: "ac-project-panel-foot" }, [
      el("button", {
        className: "ac-button ac-primary",
        id: "consoleAddProject",
        attrs: {
          type: "button",
          disabled: addDisabled ? "disabled" : undefined,
          title: addHint || undefined,
        },
        text: `+ ${t("projectAdd")}`,
        on: { click: () => { void openAddModal(); } },
      }),
      capabilities.available && capabilities.hostLabel
        ? el("span", {
            className: "ac-project-panel-host",
            text: t("projectHostConnected", { host: capabilities.hostLabel }),
          })
        : null,
      addHint
        ? el("p", { className: "ac-hint ac-project-panel-hint", text: addHint })
        : null,
    ]);
    switcherPanel.append(footer);
    updateButton();
  }

  function buildSwitcher() {
    if (switcherRoot) return switcherRoot;
    switcherDot = el("span", {
      className: "ac-project-dot",
      attrs: { "aria-hidden": "true", "data-project-online": "unknown" },
      text: "○",
    });
    switcherName = el("span", { className: "ac-project-name", id: "consoleProjectSwitcherName" });
    switcherButton = el(
      "button",
      {
        className: "ac-project-button",
        id: "consoleProjectSwitcherButton",
        attrs: {
          type: "button",
          "aria-haspopup": "dialog",
          "aria-expanded": "false",
          "data-project-switcher-button": "true",
        },
        on: {
          click: () => {
            if (panelOpen) closePanel();
            else openPanel();
          },
        },
      },
      [
        el("span", { className: "ac-project-button-label", text: t("projectLabel") }),
        el("span", { className: "ac-project-button-value" }, [switcherDot, switcherName]),
        el("span", { className: "ac-project-caret", attrs: { "aria-hidden": "true" }, text: "▾" }),
      ]
    );
    switcherPanel = el("div", {
      className: "ac-project-panel",
      id: "consoleProjectSwitcherPanel",
      hidden: true,
      attrs: {
        role: "dialog",
        "aria-label": t("projectSwitcherTitle"),
        "data-project-switcher-panel": "true",
      },
    });
    switcherRoot = el("div", { className: "ac-project-switcher", id: "consoleProjectSwitcher" }, [
      switcherButton,
      switcherPanel,
    ]);
    updateButton();
    ensureDocumentListeners();
    return switcherRoot;
  }

  async function refresh() {
    const seq = ++refreshSeq;
    listStatus = "loading";
    listError = "";
    capabilitiesStatus = "loading";
    if (panelOpen) renderPanel();
    updateButton();
    let nextProjects = [];
    let nextListStatus = "ok";
    let nextListError = "";
    try {
      const raw = await bridge.api("/v1/projects");
      if (seq !== refreshSeq) return projects;
      nextProjects = normalizeProjectList(raw);
    } catch (error) {
      if (seq !== refreshSeq) return projects;
      nextProjects = [];
      nextListStatus = "error";
      nextListError = safeErrorText(error);
    }
    let nextCapabilities = normalizeHostCapabilities(null);
    let nextCapabilitiesStatus = "ready";
    try {
      const raw = await bridge.api("/v1/host/capabilities");
      if (seq !== refreshSeq) return projects;
      nextCapabilities = normalizeHostCapabilities(raw);
    } catch {
      if (seq !== refreshSeq) return projects;
      nextCapabilities = normalizeHostCapabilities({
        available: false,
        reason: "host_bridge_unavailable",
      });
      nextCapabilitiesStatus = "error";
    }
    if (panelOpen && nextCapabilities.canListProjects && nextProjects.some((item) => item.registered)) {
      try {
        const local = await bridge.api("/v1/host/projects");
        if (seq !== refreshSeq) return projects;
        nextProjects = withRefreshAccess(nextProjects, nextCapabilities, local);
      } catch {
        if (seq !== refreshSeq) return projects;
        // Switching still works when local checks are unavailable.
      }
    }
    projects = nextProjects;
    listStatus = nextListStatus;
    listError = nextListError;
    capabilities = nextCapabilities;
    capabilitiesStatus = nextCapabilitiesStatus;
    updateButton();
    if (panelOpen) renderPanel();
    return projects;
  }

  function sync() {
    updateButton();
    if (panelOpen) renderPanel();
  }

  function ensureDocumentListeners() {
    if (documentListenersBound || typeof document === "undefined") return;
    documentListenersBound = true;
    document.addEventListener("click", (event) => {
      if (!panelOpen || !switcherRoot) return;
      if (containsText(switcherRoot, event.target)) return;
      closePanel();
    });
    document.addEventListener(
      "keydown",
      (event) => {
        if (event.key === "Escape") {
          if (modal.handleKeydown(event)) return;
          if (panelOpen) {
            event.preventDefault();
            event.stopPropagation();
            closePanel();
            if (switcherButton) switcherButton.focus();
          }
          return;
        }
        if (event.key === "Tab") modal.handleKeydown(event);
      },
      true
    );
  }

  return {
    buildSwitcher,
    refresh,
    sync,
    getProjects: () => projects.slice(),
    getCapabilities: () => ({ ...capabilities }),
    openAddModal,
    closeAll: () => {
      closePanel();
      modal.closeModal();
    },
    isModalOpen: () => modal.isOpen(),
  };
}
