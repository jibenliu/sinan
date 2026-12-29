/*
 * Add-project modal controller for the local Host bridge.
 *
 * Owns the overlay, modal state and Host bridge calls (directory browse,
 * preview, add). Rendering lives in modal-view.js; the project manager passes
 * refresh/select/focus callbacks so switcher state stays in the facade
 * projects.js.
 */

import { el } from "../../core/dom.js";
import {
  PROJECT_ID_PATTERN,
  normalizeDirectoryListing,
  normalizeProjectPreview,
} from "../../core/projects.js";
import { safeErrorText } from "../dom.js";
import { t } from "../language.js";
import {
  renderBrowseStep,
  renderConfirmStep,
} from "./modal-view.js";

const NODE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

export function createProjectModal({
  bridge,
  refresh,
  onSelectProject,
  closePanel,
  notice,
  ensureCapabilities,
  getSwitcherButton,
}) {
  let modalOverlay = null;
  let modalState = null;
  let browseSeq = 0;
  let previewSeq = 0;

  function closeModal({ restoreFocus = true } = {}) {
    if (!modalState) return;
    if (modalState.busy && restoreFocus) return;
    const previous = modalState.previousFocus;
    modalState = null;
    if (modalOverlay) {
      modalOverlay.remove();
      modalOverlay = null;
    }
    if (restoreFocus) {
      try {
        const switcherButton = getSwitcherButton ? getSwitcherButton() : null;
        if (previous && typeof previous.focus === "function" && document.contains(previous)) {
          previous.focus();
        } else if (switcherButton) {
          switcherButton.focus();
        }
      } catch {
        // Focus restoration is best effort.
      }
    }
  }

  function renderModal() {
    if (!modalState) return;
    if (!modalOverlay) {
      modalOverlay = el("div", {
        className: "ac-project-modal-backdrop",
        attrs: { "data-project-modal": "true" },
        on: {
          click: (event) => {
            if (event.target === modalOverlay) closeModal();
          },
        },
      });
      document.body.append(modalOverlay);
    }
    const dialog = el("div", {
      className: "ac-project-modal",
      id: "consoleProjectModal",
      attrs: {
        role: "dialog",
        "aria-modal": "true",
        "aria-labelledby": "projectAddTitle",
        tabindex: "-1",
      },
    });
    const actions = {
      closeModal,
      renderModal,
      loadDirectory,
      loadPreview,
      submitAdd,
    };
    if (modalState.step === "browse") renderBrowseStep(dialog, modalState, actions);
    else renderConfirmStep(dialog, modalState, actions);
    modalOverlay.replaceChildren(dialog);
    const focusTarget =
      (modalState.focusId && document.getElementById(modalState.focusId)) ||
      (modalState.focusPending ? document.getElementById("projectAddTitle") : null);
    modalState.focusId = "";
    modalState.focusPending = false;
    if (focusTarget && typeof focusTarget.focus === "function") {
      try {
        focusTarget.focus();
      } catch {
        // Focus is best effort.
      }
    }
  }

  async function loadDirectory(path) {
    if (!modalState) return;
    const seq = ++browseSeq;
    modalState.browse = {
      ...modalState.browse,
      status: "loading",
      pathInput: path || "",
      error: "",
    };
    modalState.error = "";
    renderModal();
    try {
      const query = path ? `?path=${encodeURIComponent(path)}` : "";
      const raw = await bridge.api(`/v1/host/fs/directories${query}`);
      if (!modalState || seq !== browseSeq) return;
      const listing = normalizeDirectoryListing(raw);
      modalState.browse = {
        status: "ok",
        path: listing.path,
        pathInput: listing.path,
        parent: listing.parent,
        home: listing.home,
        entries: listing.entries,
        truncated: listing.truncated,
        error: "",
      };
      renderModal();
    } catch (error) {
      if (!modalState || seq !== browseSeq) return;
      modalState.browse = {
        ...modalState.browse,
        status: "error",
        error: safeErrorText(error),
      };
      renderModal();
    }
  }

  async function loadPreview(path) {
    if (!modalState) return;
    const seq = ++previewSeq;
    modalState.step = "confirm";
    modalState.preview = { status: "loading", data: null, error: "" };
    modalState.error = "";
    modalState.focusPending = true;
    renderModal();
    try {
      const raw = await bridge.api("/v1/host/projects/preview", {
        method: "POST",
        body: { path },
      });
      if (!modalState || seq !== previewSeq) return;
      const data = normalizeProjectPreview(raw);
      const valid = data.profileCandidates.filter((item) => item.valid);
      if (!modalState.profilePath || !valid.some((item) => item.path === modalState.profilePath)) {
        modalState.profilePath = valid.length ? valid[0].path : "";
      }
      const selected = valid.find((item) => item.path === modalState.profilePath);
      if (!modalState.displayNameTouched || !modalState.displayName) {
        modalState.displayName = data.displayName || "";
      }
      if (!modalState.projectIdTouched || !modalState.projectId) {
        modalState.projectId = selected?.projectId || "";
      }
      modalState.preview = { status: "ready", data, error: "" };
      renderModal();
    } catch (error) {
      if (!modalState || seq !== previewSeq) return;
      modalState.preview = {
        status: "error",
        data: null,
        error: safeErrorText(error),
      };
      renderModal();
    }
  }

  async function submitAdd() {
    if (!modalState || modalState.busy) return;
    const preview = modalState.preview.data;
    const selected = preview
      ? preview.profileCandidates.find(
          (candidate) => candidate.valid && candidate.path === modalState.profilePath
        )
      : null;
    if (!selected) {
      modalState.error = t("projectProfileRequired");
      renderModal();
      return;
    }
    const displayName = modalState.displayName.trim();
    if (!displayName) {
      modalState.error = t("projectDisplayNameRequired");
      renderModal();
      return;
    }
    const projectId = modalState.projectId.trim();
    if (projectId && !PROJECT_ID_PATTERN.test(projectId)) {
      modalState.error = t("projectInvalidId");
      renderModal();
      return;
    }
    const nodeId = modalState.nodeId.trim();
    if (nodeId && !NODE_ID_PATTERN.test(nodeId)) {
      modalState.error = t("projectInvalidNodeId");
      renderModal();
      return;
    }
    const payload = {
      path: preview.path,
      profilePath: selected.path,
      displayName,
    };
    if (projectId) payload.projectId = projectId;
    else if (selected.projectId) payload.projectId = selected.projectId;
    if (nodeId) payload.nodeId = nodeId;
    modalState.busy = true;
    modalState.error = "";
    renderModal();
    let result;
    try {
      result = await bridge.api("/v1/host/projects", {
        method: "POST",
        body: payload,
      });
    } catch (error) {
      if (!modalState) return;
      modalState.busy = false;
      modalState.error = safeErrorText(error);
      renderModal();
      return;
    }
    const project = result && result.project ? result.project : {};
    const newId = typeof project.projectId === "string" ? project.projectId : "";
    const worker = project.worker && typeof project.worker === "object" ? project.worker : {};
    const workerState = typeof worker.state === "string" ? worker.state : "";
    const workerError = typeof worker.error === "string" ? worker.error : "";
    const label = project.displayName || displayName || newId;
    closeModal({ restoreFocus: false });
    await refresh();
    if (newId && typeof onSelectProject === "function") {
      await onSelectProject(newId);
    }
    if (workerState === "failed" || workerState === "degraded") {
      notice(t("projectAddedWorkerFailed", { project: label, error: workerError || workerState }), "warning");
    } else {
      notice(t("projectAdded", { project: label }), "info");
    }
    const switcherButton = getSwitcherButton ? getSwitcherButton() : null;
    if (switcherButton) {
      try {
        switcherButton.focus();
      } catch {
        // Best effort.
      }
    }
    globalThis.setTimeout(() => {
      void refresh();
    }, 1200);
  }

  async function openAddModal() {
    if (modalState) return;
    const capabilities = await ensureCapabilities();
    if (modalState) return;
    if (!capabilities.available || !capabilities.canAddProject) {
      notice(t("projectAddUnavailable"), "warning");
      return;
    }
    closePanel();
    modalState = {
      step: "browse",
      previousFocus: document.activeElement,
      browse: {
        status: "idle",
        path: "",
        pathInput: "",
        parent: null,
        home: "",
        entries: [],
        truncated: false,
        error: "",
      },
      preview: { status: "idle", data: null, error: "" },
      displayName: "",
      displayNameTouched: false,
      projectId: "",
      projectIdTouched: false,
      profilePath: "",
      nodeId: "",
      error: "",
      busy: false,
      focusId: "",
      focusPending: true,
    };
    browseSeq += 1;
    previewSeq += 1;
    renderModal();
    await loadDirectory("");
  }

  function handleKeydown(event) {
    if (event.key === "Escape") {
      if (!modalState) return false;
      if (!modalState.busy) {
        event.preventDefault();
        event.stopPropagation();
        closeModal();
      }
      return true;
    }
    if (event.key === "Tab" && modalState && modalOverlay) {
      const dialog = modalOverlay.querySelector(".ac-project-modal");
      if (!dialog) return false;
      const focusable = Array.from(
        dialog.querySelectorAll(
          'button:not([disabled]), input:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'
        )
      ).filter((node) => node.offsetParent !== null || node === document.activeElement);
      if (!focusable.length) return false;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
    return false;
  }

  return {
    openAddModal,
    closeModal,
    isOpen: () => Boolean(modalState),
    handleKeydown,
  };
}
