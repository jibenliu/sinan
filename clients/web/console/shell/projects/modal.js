/*
 * Project setup and revalidation controller for the local Host bridge.
 *
 * Owns the overlay, modal state and Host bridge calls (directory browse,
 * preview, add, refresh). Rendering lives in modal-view.js; the project manager passes
 * refresh/select/focus callbacks so switcher state stays in the facade
 * projects.js.
 */

import { el } from "../../core/dom.js";
import {
  PROJECT_ID_PATTERN,
  canIncludeModule,
  confirmedRefresh,
  normalizeDirectoryListing,
  normalizeProjectPreview,
  normalizeProjectRefresh,
} from "../../core/projects.js";
import { safeErrorText } from "../dom.js";
import { t } from "../language.js";
import { defaultDraft, draftChoices } from "./helpers.js";
import {
  renderBrowseStep,
  renderConfirmStep,
  renderOutputStep,
  renderRefreshStep,
  renderResetStep,
  renderTestSetupStep,
} from "./modal-view.js";

const NODE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

function draftError(error, codeFallback = "") {
  if (["DRAFT_STALE", "CODE_DRAFT_STALE"].includes(error?.code)) return t("projectDraftStale");
  if (error?.code === "REFRESH_SCOPE_CHANGED") return t("projectRefreshScope");
  if (error?.code === "REFRESH_CASES_REMOVED") return t("projectRefreshRemoved");
  if (error?.code === "PROJECT_HAS_ACTIVE_TASKS") return t("projectRefreshActive");
  if (error?.code === "TEST_ALREADY_RUNNING") return t("projectTestBusy");
  if (codeFallback) return t(codeFallback);
  if (error?.code === "DRAFT_OUTPUT_BLOCKED") return t("projectDraftOutputBlocked");
  if (error?.code === "INVALID_OUTPUT_DIRECTORY") return t("projectOutputInvalid");
  if (error?.code === "OUTPUT_DIRECTORY_SOURCE_OVERLAP") return t("projectOutputSource");
  if (error?.code === "OUTPUT_DIRECTORY_HOST_DATA") return t("projectOutputHost");
  if (["OUTPUT_DIRECTORY_PROJECT_OVERLAP", "OUTPUT_DIRECTORY_REGISTERED"].includes(error?.code)) {
    return t("projectOutputConflict");
  }
  if (["DRAFT_INVALID", "DRAFT_UNAVAILABLE"].includes(error?.code)) return t("projectDraftInvalid");
  return safeErrorText(error);
}

function addRelated(payload, related) {
  if (related.length) payload.relatedRevisions = related.map((draft) => draft.revision);
}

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
    // Ignore queued events from a replaced dialog, including a second click on Run or Add.
    const current = (action) => (...args) => {
      if (document.getElementById("consoleProjectModal") === dialog) return action(...args);
    };
    const actions = {
      closeModal,
      renderModal,
      loadDirectory: current(loadDirectory),
      loadPreview: current(loadPreview),
      selectDraft: current(selectDraft),
      toggleRelated: current(toggleRelated),
      validateDraft: current(() => loadPreview(modalState.preview.data.path, modalState.draft)),
      submitAdd: current(submitAdd),
      applyRefresh: current(applyRefresh),
      saveOutput: current(saveOutputSettings),
      saveTestSetup: current(saveTestSetup),
      saveResetProfile: current(saveResetProfile),
    };
    if (modalState.step === "output") renderOutputStep(dialog, modalState, actions);
    else if (modalState.step === "testSetup") renderTestSetupStep(dialog, modalState, actions);
    else if (modalState.step === "resetProfile") renderResetStep(dialog, modalState, actions);
    else if (modalState.refreshProject) renderRefreshStep(dialog, modalState, actions);
    else if (modalState.step === "browse") renderBrowseStep(dialog, modalState, actions);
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

  function selectDraft(draft, focusId) {
    if (modalState.busy || modalState.refreshProject || modalState.draft === draft) return;
    if (modalState.draft) {
      modalState.draft.validationId = "";
      modalState.draft.validation = null;
    }
    modalState.draft = draft;
    modalState.related = [];
    modalState.error = "";
    modalState.focusId = focusId;
    renderModal();
  }

  function toggleRelated(item, focusId) {
    const { draft, related, busy, preview } = modalState;
    if (busy || !draft?.engine || preview.data.active?.includes(item)) return;
    if (related.includes(item)) {
      modalState.related = related.filter((choice) => choice !== item);
    } else {
      if (!canIncludeModule([draft, ...related], item)) return;
      modalState.related = [...related, item];
    }
    draft.validation = null;
    draft.validationId = "";
    modalState.error = "";
    modalState.focusId = focusId;
    renderModal();
  }

  async function loadPreview(path, draft = null) {
    if (!modalState || modalState.busy) return;
    const { refreshProject, related, preview } = modalState;
    const codeRequest = draft?.engine ? {
      path, kind: preview.data.kind, draft, related,
      previousCount: preview.data.previousCount, activeCount: preview.data.active?.length,
    } : null;
    const validateDraft = draft && !codeRequest ? draft.revision : "";
    const body = refreshProject ? { projectId: refreshProject.projectId } : { path };
    if (codeRequest) {
      if (!refreshProject) body.kind = codeRequest.kind;
      body.validateCodeDraft = draft.revision;
      body.confirmTestRun = true;
      addRelated(body, related);
      if (draft.isolation === "operator") body.confirmOperatorRun = true;
    } else if (validateDraft) body.validateDraft = validateDraft;
    const seq = ++previewSeq;
    modalState.step = "confirm";
    modalState.draft = null;
    modalState.related = [];
    modalState.preview = { status: "loading", data: null, validating: Boolean(draft), code: Boolean(codeRequest) };
    modalState.error = "";
    modalState.focusPending = true;
    renderModal();
    try {
      const route = refreshProject ? "/v1/host/projects/refresh" : "/v1/host/projects/preview";
      const raw = await bridge.api(route, { method: "POST", body });
      if (modalState?.step !== "confirm" || seq !== previewSeq) return;
      const data = refreshProject ? normalizeProjectRefresh(raw, body.projectId, codeRequest)
        : normalizeProjectPreview(raw, validateDraft, codeRequest);
      const choices = data ? draftChoices(data) : [];
      // Only the exact requested proposal can carry a normalized test result.
      const choice = refreshProject ? (data?.needsCode ? defaultDraft(choices) : data?.active[0])
        : codeRequest ? choices.find((item) => item.validation)
        : validateDraft ? choices.find((item) => item.revision === draft.revision && item.validationId)
          : defaultDraft(choices);
      if (!data || (!refreshProject && (path !== data.path || path !== raw?.path)) || (codeRequest && !choice?.validation) ||
          (validateDraft && !choice?.validationId)) {
        modalState.preview = { status: "error", data: null, error: t("projectDraftStale") };
        renderModal();
        return;
      }
      if (!refreshProject) setAddDefaults(data, choices);
      modalState.draft = choice;
      modalState.related = codeRequest
        ? related.map((old) => choices.find((item) => item.revision === old.revision))
        : data.active?.slice(1) || [];
      modalState.preview = { status: "ready", data, error: "" };
      if (codeRequest) modalState.focusId = "projectCodeValidation";
      if (validateDraft) modalState.focusId = "projectDraftValidated";
      renderModal();
    } catch (error) {
      if (modalState?.step !== "confirm" || seq !== previewSeq) return;
      modalState.preview = {
        status: "error",
        data: null,
        error: draftError(error, codeRequest ? "projectCodeRunUnknown" : refreshProject ? "projectRefreshError" : ""),
      };
      renderModal();
    }
  }

  function setAddDefaults(data, choices) {
    if (modalState.reviewPath !== data.path) {
      modalState.reviewPath = data.path;
      modalState.displayNameTouched = false;
      modalState.projectIdTouched = false;
      modalState.nodeId = "";
    }
    const valid = data.profileCandidates.filter((item) => item.valid);
    modalState.profilePath = valid.length === 1 ? valid[0].path : "";
    const selected = valid.find((item) => item.path === modalState.profilePath);
    if (!modalState.displayNameTouched || !modalState.displayName) {
      modalState.displayName = data.displayName || "";
    }
    if (choices.length || valid.length > 1) {
      modalState.nodeId = "";
      modalState.projectIdTouched = false;
    }
    if (!modalState.projectIdTouched || !modalState.projectId) {
      modalState.projectId = selected?.projectId || "";
    }
  }

  async function applyRefresh() {
    const { refreshProject, preview, busy, draft, related } = modalState;
    if (!refreshProject || busy || preview.status !== "ready" || !draft?.validationId) return;
    const { projectId, displayName } = refreshProject;
    const body = { projectId, codeRevision: draft.revision, confirmCodeDraft: true, validationId: draft.validationId };
    addRelated(body, related);
    modalState.busy = true;
    renderModal();
    try {
      const raw = await bridge.api("/v1/host/projects/refresh", { method: "POST", body });
      if (!confirmedRefresh(raw, projectId, preview.data.previousCount, [draft, ...related])) {
        throw new Error();
      }
    } catch (error) {
      if (preview !== modalState?.preview) return;
      modalState.busy = false;
      modalState.draft = null;
      modalState.preview = { status: "error", data: null, error: draftError(error, "projectRefreshUnknown") };
      renderModal();
      return;
    }
    if (preview !== modalState?.preview) return;
    modalState.busy = false;
    closeModal();
    notice(t("projectRefreshDone", { project: displayName, count: draft.validation.passed }), "info");
    await refresh();
  }

  async function submitAdd() {
    if (modalState?.step !== "confirm" || modalState.busy || modalState.preview.status !== "ready") return;
    const preview = modalState.preview.data;
    const draft = modalState.draft;
    const validationId = draft?.validationId;
    const selected = preview.profileCandidates.find(
      (candidate) => candidate.valid && candidate.path === modalState.profilePath
    );
    if (draft && !validationId) return;
    if (!draft && (!selected || !preview.canAdd)) {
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
    const projectId = draft ? "" : modalState.projectId.trim();
    if (projectId && !PROJECT_ID_PATTERN.test(projectId)) {
      modalState.error = t("projectInvalidId");
      renderModal();
      return;
    }
    const nodeId = draft ? "" : modalState.nodeId.trim();
    if (nodeId && !NODE_ID_PATTERN.test(nodeId)) {
      modalState.error = t("projectInvalidNodeId");
      renderModal();
      return;
    }
    const payload = { path: preview.path, displayName };
    if (draft?.engine) {
      Object.assign(payload, { kind: preview.kind, confirmCodeDraft: true, codeRevision: draft.revision, validationId });
      addRelated(payload, modalState.related);
    } else if (draft) {
      Object.assign(payload, { confirmDraft: true, validationId });
      if (draft.kind === "workspace") payload.draftKind = "workspace";
    } else payload.profilePath = selected.path;
    if (projectId) payload.projectId = projectId;
    else if (selected?.projectId) payload.projectId = selected.projectId;
    if (nodeId) payload.nodeId = nodeId;
    modalState.busy = true;
    modalState.error = "";
    renderModal();
    let project;
    try {
      const result = await bridge.api("/v1/host/projects", {
        method: "POST",
        body: payload,
      });
      project = result?.project;
      if (typeof project?.projectId !== "string" || !PROJECT_ID_PATTERN.test(project.projectId) ||
          (project.sourcePath !== undefined && project.sourcePath !== preview.path) ||
          (payload.kind && project.kind !== undefined && project.kind !== payload.kind)) {
        throw new Error(t("projectCodeAddUnknown"));
      }
    } catch (error) {
      if (preview !== modalState?.preview.data) return;
      modalState.busy = false;
      if (draft?.engine) {
        modalState.draft = null;
        modalState.preview = { status: "error", data: null, error: draftError(error, "projectCodeAddUnknown") };
      } else {
        if (draft) draft.validationId = "";
        modalState.error = draftError(error);
      }
      renderModal();
      return;
    }
    if (preview !== modalState?.preview.data) return;
    const newId = project.projectId;
    const worker = project.worker && typeof project.worker === "object" ? project.worker : {};
    const workerState = typeof worker.state === "string" ? worker.state : "";
    const label = displayName;
    closeModal({ restoreFocus: false });
    await refresh();
    if (typeof onSelectProject === "function") {
      await onSelectProject(newId);
    }
    if (workerState === "failed" || workerState === "degraded") {
      notice(t("projectAddedWorkerFailed", { project: label }), "warning");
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
      draft: null,
      related: [],
      reviewPath: "",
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

  async function openRefreshModal(project) {
    if (modalState) return;
    closePanel();
    modalState = {
      previousFocus: getSwitcherButton?.() || document.activeElement, refreshProject: project,
      draft: null, related: [], busy: false,
    };
    browseSeq += 1;
    await loadPreview();
  }

  async function openOutputModal(project) {
    if (modalState || !project?.projectId || !project.outputSettings) return;
    closePanel();
    modalState = {
      step: "output",
      previousFocus: getSwitcherButton?.() || document.activeElement,
      outputProject: {
        projectId: project.projectId,
        displayName: project.displayName || project.projectId,
      },
      output: {
        applyToSource: project.outputSettings.applyToSource === true,
        directory: project.outputSettings.directory || "",
        effectiveDirectory: project.outputSettings.effectiveDirectory,
        defaultDirectory: project.outputSettings.defaultDirectory,
      },
      error: "",
      busy: false,
      focusId: "projectOutputApply",
    };
    renderModal();
  }

  async function saveOutputSettings() {
    if (modalState?.step !== "output" || modalState.busy) return;
    const { outputProject, output } = modalState;
    const directory = output.directory.trim();
    modalState.busy = true;
    modalState.error = "";
    renderModal();
    let result;
    try {
      result = await bridge.api(
        `/v1/host/projects/${encodeURIComponent(outputProject.projectId)}/output`,
        {
          method: "POST",
          body: {
            applyToSource: output.applyToSource,
            directory: directory || null,
          },
        }
      );
      if (result?.project?.projectId !== outputProject.projectId ||
          !result.project.outputSettings) throw new Error(t("projectOutputUnknown"));
    } catch (error) {
      if (modalState?.step !== "output") return;
      modalState.busy = false;
      modalState.error = error?.code === "PROJECT_HAS_ACTIVE_TASKS"
        ? t("projectOutputActive")
        : draftError(error, "projectOutputUnknown");
      renderModal();
      return;
    }
    if (modalState?.step !== "output") return;
    modalState.busy = false;
    closeModal();
    notice(t("projectOutputSaved", { project: outputProject.displayName }), "info");
    await refresh();
  }

  async function openTestSetupModal(project) {
    if (modalState || !project?.projectId || project.canConfigureTestSetup !== true) return;
    closePanel();
    modalState = {
      step: "testSetup",
      previousFocus: getSwitcherButton?.() || document.activeElement,
      testSetupProject: {
        projectId: project.projectId,
        displayName: project.displayName || project.projectId,
      },
      testSetup: {
        enabled: Boolean(project.testSetup),
        command: project.testSetup?.commandText || "",
        timeoutSeconds: String(project.testSetup?.timeoutSeconds || 300),
        confirmed: false,
      },
      error: "",
      busy: false,
      focusId: "projectTestSetupEnabled",
    };
    renderModal();
  }

  async function saveTestSetup() {
    if (modalState?.step !== "testSetup" || modalState.busy) return;
    const { testSetupProject, testSetup } = modalState;
    if (testSetup.enabled && !testSetup.command.trim()) {
      modalState.error = t("projectTestSetupCommandRequired");
      renderModal();
      return;
    }
    const timeout = Number(testSetup.timeoutSeconds);
    if (testSetup.enabled && (!Number.isInteger(timeout) || timeout < 1 || timeout > 600)) {
      modalState.error = t("projectTestSetupTimeoutInvalid");
      renderModal();
      return;
    }
    modalState.busy = true;
    modalState.error = "";
    renderModal();
    let result;
    try {
      result = await bridge.api(
        `/v1/host/projects/${encodeURIComponent(testSetupProject.projectId)}/test-setup`,
        {
          method: "POST",
          body: {
            enabled: testSetup.enabled,
            command: testSetup.enabled ? testSetup.command.trim() : null,
            timeoutSeconds: Number.isInteger(timeout) ? timeout : 300,
            confirmSetup: testSetup.confirmed === true,
          },
        }
      );
      if (result?.project?.projectId !== testSetupProject.projectId) {
        throw new Error(t("projectTestSetupUnknown"));
      }
    } catch (error) {
      if (modalState?.step !== "testSetup") return;
      modalState.busy = false;
      modalState.error = error?.code === "PROJECT_HAS_ACTIVE_TASKS"
        ? t("projectTestSetupActive")
        : error?.code === "TEST_SETUP_UNAVAILABLE"
          ? t("projectTestSetupUnavailable")
          : draftError(error, "projectTestSetupUnknown");
      renderModal();
      return;
    }
    if (modalState?.step !== "testSetup") return;
    modalState.busy = false;
    closeModal();
    notice(t("projectTestSetupSaved", { project: testSetupProject.displayName }), "info");
    await refresh();
  }

  async function openResetModal(project) {
    if (modalState || !project?.projectId || project.canResetProfile !== true) return;
    closePanel();
    modalState = {
      step: "resetProfile",
      previousFocus: getSwitcherButton?.() || document.activeElement,
      resetProject: {
        projectId: project.projectId,
        displayName: project.displayName || project.projectId,
        kind: project.profileResetKind === "remove-tests" ? "remove-tests" : "use-workspace",
      },
      reset: { confirmed: false },
      error: "",
      busy: false,
      focusId: "projectResetConfirm",
    };
    renderModal();
  }

  async function saveResetProfile() {
    if (modalState?.step !== "resetProfile" || modalState.busy) return;
    if (modalState.reset.confirmed !== true) return;
    const { resetProject } = modalState;
    modalState.busy = true;
    modalState.error = "";
    renderModal();
    let result;
    try {
      result = await bridge.api(
        `/v1/host/projects/${encodeURIComponent(resetProject.projectId)}/reset-profile`,
        { method: "POST", body: { confirmReset: true } }
      );
      if (result?.project?.projectId !== resetProject.projectId) {
        throw new Error(t("projectResetUnknown"));
      }
    } catch (error) {
      if (modalState?.step !== "resetProfile") return;
      modalState.busy = false;
      modalState.error = error?.code === "PROJECT_HAS_ACTIVE_TASKS"
        ? t("projectResetActive")
        : error?.code === "PROFILE_ALREADY_GENERAL"
          ? t("projectResetAlready")
          : error?.code === "PROFILE_NOT_MANAGED"
            ? t("projectResetUnavailable")
            : draftError(error, "projectResetUnknown");
      renderModal();
      return;
    }
    if (modalState?.step !== "resetProfile") return;
    modalState.busy = false;
    closeModal();
    notice(t(resetProject.kind === "remove-tests"
      ? "projectResetTestsSaved"
      : "projectResetWorkspaceSaved", { project: resetProject.displayName }), "info");
    await refresh();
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
    openRefreshModal,
    openOutputModal,
    openTestSetupModal,
    openResetModal,
    closeModal,
    isOpen: () => Boolean(modalState),
    handleKeydown,
  };
}
