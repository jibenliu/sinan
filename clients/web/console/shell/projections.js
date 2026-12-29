// Own the SOP and evidence request sequences and partial refresh keys for the current task.

import { byId } from "../core/dom.js";
import { formatTime, cleanText } from "../core/format.js";
import {
  sopContentSignature, evidenceContentSignature, normalizeSopProjection,
  normalizeEvidenceBundles,
} from "../core/sop.js";
import { renderEvidencePanel } from "../panels/evidence.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "../panels/focus.js";
import { renderSopPanel } from "../panels/sop.js";
import { safeErrorText } from "./dom.js";
import { locale, t } from "./language.js";
import { isHidden } from "./session.js";

function panelStateKey(entry) {
  if (!entry) return "";
  return JSON.stringify({
    taskId: entry.taskId,
    status: entry.status,
    error: entry.error,
    stale: entry.stale,
    data: entry.data || null,
  });
}

export { panelStateKey };

export function createProjectionController({ readWorkspace, workbenchTask, bridge, acceptance }) {
  const panelState = {
    sop: {
      taskId: "",
      status: "idle",
      data: null,
      error: "",
      stale: false,
      truncated: false,
      requestSeq: 0,
      inFlight: false,
    },
    evidence: {
      taskId: "",
      status: "idle",
      data: null,
      error: "",
      stale: false,
      requestSeq: 0,
      inFlight: false,
    },
    panelsTaskId: "",
    panelsKey: "",
    panelsFetchedAt: 0,
    panelsRenderKey: "",
  };

  function readProjections() {
    const { sop, evidence } = panelState;
    return { sop, evidence };
  }

  function lastPanelKey() {
    return panelState.panelsKey;
  }

  /* Stage 2 read-only SOP / evidence panels -------------------------------- */

  function workspacePanelTaskId() {
    const state = readWorkspace();
    if (!state.workspace || state.createMode) return "";
    const workspaceTask = state.workspace.taskId || "";
    if (workspaceTask) return workspaceTask;
    return (state.currentTask && state.currentTask.taskId) || "";
  }

  function panelRefreshKey(taskId) {
    const state = readWorkspace();
    const task = state.currentTask;
    const approval = state.currentApproval;
    return JSON.stringify({
      taskId,
      project: state.project,
      rev: (task && task.rev) || "",
      phase: (task && task.phase) || "",
      goalVersion: (task && task.goalVersion) || "",
      approvalId: (approval && approval.approvalId) || "",
      approvalState: (approval && approval.state) || "",
      approvalRev: (approval && approval.approvalRev) || "",
      decisionCount: (approval && approval.decisionCount) || 0,
    });
  }

  function resetWorkspacePanels(taskId = "") {
    acceptance.reset();
    const sopSeq = panelState.sop.requestSeq + 1;
    const evidenceSeq = panelState.evidence.requestSeq + 1;
    panelState.sop = {
      taskId,
      status: "idle",
      data: null,
      error: "",
      stale: false,
      truncated: false,
      requestSeq: sopSeq,
      inFlight: false,
    };
    panelState.evidence = {
      taskId,
      status: "idle",
      data: null,
      error: "",
      stale: false,
      requestSeq: evidenceSeq,
      inFlight: false,
    };
    panelState.panelsTaskId = taskId;
    panelState.panelsKey = "";
    panelState.panelsFetchedAt = 0;
    panelState.panelsRenderKey = "";
  }

  function panelRenderSignature(taskId) {
    const sopData = panelState.sop.data;
    let sopKey;
    if (sopData) {
      const stale = Boolean(panelState.sop.error);
      sopKey = JSON.stringify({
        kind: "data",
        sig: sopContentSignature(sopData, { truncated: panelState.sop.truncated === true }),
        stale,
        error: stale ? panelState.sop.error || "" : "",
      });
    } else {
      const isError = panelState.sop.status === "error";
      sopKey = JSON.stringify({
        kind: isError ? "error" : "loading",
        error: isError ? panelState.sop.error || "" : "",
      });
    }
    const evidenceData = panelState.evidence.data;
    let evidenceKey;
    if (evidenceData) {
      const stale = Boolean(panelState.evidence.error);
      evidenceKey = JSON.stringify({
        kind: "data",
        sig: evidenceContentSignature(evidenceData),
        stale,
        error: stale ? panelState.evidence.error || "" : "",
      });
    } else {
      const isError = panelState.evidence.status === "error";
      evidenceKey = JSON.stringify({
        kind: isError ? "error" : "loading",
        error: isError ? panelState.evidence.error || "" : "",
      });
    }
    return JSON.stringify({
      taskId,
      locale: locale,
      sop: sopKey,
      evidence: evidenceKey,
    });
  }

  function updatePanelVolatileInPlace() {
    try {
      const sopPanel = byId("consoleSopPanel");
      if (sopPanel) {
        sopPanel.setAttribute(
          "data-sop-loading",
          panelState.sop.status === "loading" ? "true" : "false"
        );
        sopPanel.setAttribute(
          "data-sop-error",
          panelState.sop.status === "error" ? "true" : "false"
        );
        sopPanel.setAttribute("data-sop-stale", panelState.sop.stale ? "true" : "false");
        const data = panelState.sop.data;
        const context = byId("consoleSopContext");
        if (data && context) {
          context.setAttribute("data-evaluated-at", data.evaluatedAt || "");
          context.setAttribute("data-facts-cursor", data.factsCursor || "");
          for (const node of context.querySelectorAll("span[data-evaluated-at]")) {
            node.setAttribute("data-evaluated-at", data.evaluatedAt || "");
            node.textContent = data.evaluatedAt
              ? t("sopEvaluatedAt", {
                  time: formatTime(data.evaluatedAt) || cleanText(data.evaluatedAt, 64),
                })
              : "";
          }
          for (const node of context.querySelectorAll("span[data-facts-cursor]")) {
            node.setAttribute("data-facts-cursor", data.factsCursor || "");
            node.textContent = data.factsCursor
              ? t("sopFactsCursor", { cursor: cleanText(data.factsCursor, 128) })
              : "";
          }
        }
      }
      const evidencePanel = byId("consoleEvidencePanel");
      if (evidencePanel) {
        evidencePanel.setAttribute(
          "data-evidence-stale",
          panelState.evidence.stale ? "true" : "false"
        );
        evidencePanel.setAttribute(
          "data-evidence-error",
          panelState.evidence.status === "error" ? "true" : "false"
        );
      }
    } catch {
      // In-place volatile updates are best-effort; the next rebuild is correct.
    }
  }

  function renderWorkspacePanels() {
    acceptance.render();
    const state = readWorkspace();
    const container = byId("consoleWorkspacePanels");
    if (!container) return;
    const taskId = workspacePanelTaskId();
    const valid = Boolean(
      state.workspace &&
        !state.workspace.invalid &&
        !state.workspace.error &&
        !state.createMode &&
        taskId
    );
    if (!valid) {
      container.hidden = true;
      if (container.childElementCount) container.replaceChildren();
      panelState.panelsRenderKey = "";
      return;
    }
    const signature = panelRenderSignature(taskId);
    // 5s refresh: when normalized panel content is unchanged (ignoring volatile
    // evaluatedAt/factsCursor/taskRev), keep the existing DOM so focused stage
    // items/retry buttons, text selection and scroll survive the refresh.
    if (container.childElementCount && panelState.panelsRenderKey === signature) {
      container.hidden = false;
      updatePanelVolatileInPlace();
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    container.hidden = false;
    container.replaceChildren(renderSopPanel(panelState.sop, workbenchTask()), renderEvidencePanel(panelState.evidence));
    panelState.panelsRenderKey = signature;
    restorePanelsSnapshot(container, snapshot);
    updatePanelVolatileInPlace();
  }

  function renderWorkspacePanelsOnly() {
    renderWorkspacePanels();
  }

  async function fetchSopProjection({ force = false } = {}) {
    const state = readWorkspace();
    if (!bridge || !state.workspace || state.createMode) return;
    const taskId = workspacePanelTaskId();
    if (!taskId) return;
    if (!force && panelState.sop.inFlight && panelState.sop.taskId === taskId) return;
    const sameTask = panelState.sop.taskId === taskId;
    const previous = sameTask ? panelState.sop.data : null;
    // A refresh while an error panel is visible (no data) keeps the error panel
    // and its focused Retry button in place instead of swapping to a loading
    // panel; the retry result still replaces/updates it.
    const retryingError = sameTask && !previous && panelState.sop.status === "error";
    const seq = panelState.sop.requestSeq + 1;
    panelState.sop = {
      taskId,
      status: retryingError ? "error" : "loading",
      data: previous,
      // Keep a stale banner/error visible while a background refresh is in
      // flight so the panel DOM (and any focused stage/retry) is not rebuilt.
      error: previous || retryingError ? panelState.sop.error : "",
      stale: previous ? panelState.sop.stale : false,
      truncated: sameTask ? panelState.sop.truncated : false,
      requestSeq: seq,
      inFlight: true,
    };
    renderWorkspacePanelsOnly();
    let raw;
    try {
      raw = await bridge.api(`/v1/tasks/${encodeURIComponent(taskId)}/sop`);
    } catch (error) {
      if (seq !== panelState.sop.requestSeq || taskId !== workspacePanelTaskId()) return;
      panelState.sop = {
        ...panelState.sop,
        status: "error",
        error: safeErrorText(error, "sopErrorTitle"),
        stale: Boolean(panelState.sop.data),
        inFlight: false,
      };
      renderWorkspacePanelsOnly();
      return;
    }
    if (seq !== panelState.sop.requestSeq || taskId !== workspacePanelTaskId()) return;
    const normalized = normalizeSopProjection(raw);
    if (!normalized.ok) {
      panelState.sop = {
        ...panelState.sop,
        status: "error",
        error: normalized.error || "malformed SOP projection",
        stale: Boolean(panelState.sop.data),
        inFlight: false,
      };
      renderWorkspacePanelsOnly();
      return;
    }
    panelState.sop = {
      taskId,
      status: "ok",
      data: normalized.data,
      error: "",
      stale: false,
      truncated: normalized.truncated === true,
      requestSeq: seq,
      inFlight: false,
    };
    renderWorkspacePanelsOnly();
  }

  async function fetchEvidenceBundles({ force = false } = {}) {
    const state = readWorkspace();
    if (!bridge || !state.workspace || state.createMode) return;
    const taskId = workspacePanelTaskId();
    if (!taskId) return;
    if (!force && panelState.evidence.inFlight && panelState.evidence.taskId === taskId) return;
    const sameTask = panelState.evidence.taskId === taskId;
    const previous = sameTask ? panelState.evidence.data : null;
    const retryingError =
      sameTask && !previous && panelState.evidence.status === "error";
    const seq = panelState.evidence.requestSeq + 1;
    panelState.evidence = {
      taskId,
      status: retryingError ? "error" : "loading",
      data: previous,
      error: previous || retryingError ? panelState.evidence.error : "",
      stale: previous ? panelState.evidence.stale : false,
      requestSeq: seq,
      inFlight: true,
    };
    renderWorkspacePanelsOnly();
    let raw;
    try {
      raw = await bridge.api(
        `/v1/tasks/${encodeURIComponent(taskId)}/evidence-bundles`
      );
    } catch (error) {
      if (seq !== panelState.evidence.requestSeq || taskId !== workspacePanelTaskId()) return;
      panelState.evidence = {
        ...panelState.evidence,
        status: "error",
        error: safeErrorText(error, "evidenceErrorTitle"),
        stale: Boolean(panelState.evidence.data),
        inFlight: false,
      };
      renderWorkspacePanelsOnly();
      return;
    }
    if (seq !== panelState.evidence.requestSeq || taskId !== workspacePanelTaskId()) return;
    const normalized = normalizeEvidenceBundles(raw);
    if (!normalized.ok) {
      panelState.evidence = {
        ...panelState.evidence,
        status: "error",
        error: normalized.error || "malformed evidence response",
        stale: Boolean(panelState.evidence.data),
        inFlight: false,
      };
      renderWorkspacePanelsOnly();
      return;
    }
    panelState.evidence = {
      taskId,
      status: "ok",
      data: normalized.data,
      error: "",
      stale: false,
      requestSeq: seq,
      inFlight: false,
    };
    renderWorkspacePanelsOnly();
  }

  async function loadWorkspacePanels({ force = false } = {}) {
    const state = readWorkspace();
    if (!bridge || !state.workspace || state.createMode || isHidden()) return;
    if (state.workspace.invalid || state.workspace.error) return;
    const taskId = workspacePanelTaskId();
    if (!taskId) return;
    if (panelState.panelsTaskId !== taskId) {
      resetWorkspacePanels(taskId);
    }
    const now = Date.now();
    if (
      !force &&
      panelState.panelsTaskId === taskId &&
      panelState.panelsFetchedAt > 0 &&
      now - panelState.panelsFetchedAt < 1200
    ) {
      return;
    }
    panelState.panelsTaskId = taskId;
    panelState.panelsFetchedAt = now;
    panelState.panelsKey = panelRefreshKey(taskId);
    await Promise.all([
      acceptance.load({ force }),
      fetchSopProjection({ force }),
      fetchEvidenceBundles({ force }),
    ]);
  }

  return {
    readProjections, loadWorkspacePanels, renderWorkspacePanels, resetWorkspacePanels,
    workspacePanelTaskId, fetchSopProjection, fetchEvidenceBundles, panelRefreshKey,
    lastPanelKey,
  };
}
