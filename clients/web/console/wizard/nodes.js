import { formatTime } from "../core/format.js";
import { safeMessage } from "./text.js";
import { clearCreateError } from "./submit.js";

// Keep node recommendations, explicit harness selection and catalog freshness together.
export function createNodePicker({ ui, store, checks, createState }) {
  const { T, bridge, render } = ui;
  const { currentScope, scheduleSave, saveNow } = store;
  const { rebuildPreflight, markChanged } = checks;

  let nodesState = {
    status: "idle",
    key: "",
    items: [],
    compatible: new Set(),
    error: "",
    recommendedId: "",
  };

  const HARNESS_CHOICES = [
    { value: "codex", labelKey: "wizardHarnessCodex", hintKey: "wizardHarnessCodexHint", id: "wizardHarnessCodex" },
    { value: "claude", labelKey: "wizardHarnessClaude", hintKey: "wizardHarnessClaudeHint", id: "wizardHarnessClaude" },
  ];

  let projectTools = [];
  let projectNodes = [];

  // These are execution capabilities advertised by online workers. They do
  // not imply support for the separate, local goal-drafting endpoint.
  function recordProjectTools(items) {
    projectNodes = items;
    const tools = new Map();
    for (const item of items) {
      const value = nodeHarness(item);
      if (item?.online !== true || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(value)) continue;
      const actions = Array.isArray(item.availableActions) ? item.availableActions : [];
      const builtin = HARNESS_CHOICES.find((choice) => choice.value === value);
      const canWrite = actions.includes("write");
      const readOnly = actions.includes("read") && !canWrite;
      if (!builtin && !readOnly && !canWrite) continue;
      const previous = tools.get(value);
      if (previous && (previous.canWrite || (!canWrite && !previous.readOnly))) continue;
      tools.set(value, {
        ...(builtin || { value, id: "wizardTool-" + value, label: value,
          hintKey: readOnly ? "wizardToolReadOnly" : "wizardToolRegistered" }),
        canWrite, readOnly, canDraft: Boolean(builtin && !readOnly),
      });
    }
    projectTools = Array.from(tools.values());
  }

  function harnessValue() {
    const { draft } = store;
    const value = draft && draft.execution && typeof draft.execution.harness === "string" ? draft.execution.harness.trim() : "";
    return value.slice(0, 64);
  }

  function harnessSelected() {
    return Boolean(harnessValue());
  }

  function harnessRunnerFlag(value = harnessValue()) {
    return `--harness ${value || "codex|claude"}`;
  }

  function harnessOptions() {
    const current = harnessValue();
    const discovered = projectTools.filter((tool) => !HARNESS_CHOICES.some((choice) => choice.value === tool.value));
    const options = [...HARNESS_CHOICES, ...discovered].map((choice) => ({ ...choice, selected: current === choice.value }));
    if (current && !options.some((option) => option.value === current)) {
      options.push({
        value: current,
        labelKey: "wizardHarnessCustom",
        hintKey: "wizardHarnessCustomHint",
        id: "wizardHarnessCustomOption",
        selected: true,
        custom: true,
      });
    }
    return options;
  }

  function harnessGuidanceText() {
    const harness = harnessValue();
    return T("wizardHarnessRunnerGuidance", { harness, flag: harnessRunnerFlag(harness) });
  }

  function nodeHarness(node) {
    return (
      (node && node.environment && node.environment.harness) ||
      (node && node.harness) ||
      ""
    );
  }

  function nodeView(node) {
    const { draft } = store;
    const execution = draft.execution || {};
    const harness = nodeHarness(node);
    const declaredHarness = execution.harness || "";
    const requiredMode = execution.mode || "";
    const online = node.online === true;
    const harnessMatch = !declaredHarness || harness === declaredHarness;
    const inCompatible = nodesState.compatible.has(node.nodeId);
    const compatible = harnessMatch && inCompatible;
    const reasons = [];
    if (!online) {
      reasons.push(
        T("wizardNodeOfflineReason", {
          time: formatTime(node.lastSeen) || T("timeUnknown"),
        })
      );
    }
    if (!harnessMatch) {
      reasons.push(
        T("wizardNodeIncompatibleReason", {
          harness: declaredHarness || "?",
          mode: requiredMode || "?",
        })
      );
    } else if (!inCompatible) {
      reasons.push(
        T("wizardNodeIncompatibleReason", {
          harness: declaredHarness || "?",
          mode: requiredMode || "?",
        })
      );
    }
    return {
      node,
      nodeId: node.nodeId,
      online,
      harness,
      compatible,
      disabled: !online || !compatible,
      reasons,
      recommended: node.nodeId === nodesState.recommendedId,
    };
  }

  function nodesKey() {
    const { draft } = store;
    const execution = draft.execution || {};
    return `${currentScope().project}|${execution.harness || ""}|${execution.mode || ""}`;
  }

  function applyNodeRecommendation() {
    const { draft } = store;
    if (!harnessSelected()) {
      nodesState.recommendedId = "";
      draft.selectedNodeId = "";
      draft.execution.nodeId = "";
      return;
    }
    const views = nodesState.items.map(nodeView);
    const onlineCompatible = views.filter((view) => !view.disabled);
    const current = onlineCompatible.find((view) => view.nodeId === store.draft.selectedNodeId);
    const recommended = onlineCompatible[0] || null;
    nodesState.recommendedId = recommended ? recommended.nodeId : "";
    if (!current && recommended) {
      draft.selectedNodeId = recommended.nodeId;
      draft.execution.nodeId = recommended.nodeId;
      scheduleSave();
    } else if (current) {
      draft.selectedNodeId = current.nodeId;
      draft.execution.nodeId = current.nodeId;
    }
  }

  async function loadNodes({ force = false } = {}) {
    if (!harnessSelected()) {
      // Explicit harness is required: never fetch or auto-select nodes before
      // the user picks a harness.
      resetNodeSelection();
      if (store.draft.step === 3 || store.draft.step === 4) render();
      return;
    }
    const key = nodesKey();
    if (!force && nodesState.status !== "idle" && nodesState.status !== "error" && nodesState.key === key) {
      return;
    }
    nodesState = {
      ...nodesState,
      status: "loading",
      key,
      error: "",
      reason: "",
    };
    if (store.draft.step === 3 || store.draft.step === 4) render();
    const loading = nodesState;
    const scope = currentScope();
    const projectId = String(scope.project || "").trim();
    if (!projectId) {
      nodesState = {
        status: "ok",
        key,
        items: [],
        compatible: new Set(),
        error: "",
        recommendedId: "",
        reason: "",
      };
      applyNodeRecommendation();
      rebuildPreflight();
      if (store.draft.step === 3 || store.draft.step === 4) render();
      return;
    }
    const project = encodeURIComponent(projectId);
    const execution = store.draft.execution || {};
    const harness = encodeURIComponent(execution.harness || "");
    const mode = encodeURIComponent(execution.mode || "");
    try {
      const [all, compatible] = await Promise.all([
        bridge.api(`/v1/projects/${project}/nodes`),
        bridge.api(
          `/v1/projects/${project}/nodes?harness=${harness}&requiredMode=${mode}`
        ),
      ]);
      if (ui.destroyed || nodesState !== loading || nodesKey() !== key) return;
      const items = Array.isArray(all.nodes) ? all.nodes : [];
      recordProjectTools(items);
      const compatibleItems = Array.isArray(compatible.nodes) ? compatible.nodes : [];
      nodesState = {
        status: "ok",
        key,
        items,
        compatible: new Set(compatibleItems.map((node) => node.nodeId)),
        error: "",
        recommendedId: "",
      };
      applyNodeRecommendation();
      rebuildPreflight();
    } catch (error) {
      if (ui.destroyed || nodesState !== loading || nodesKey() !== key) return;
      nodesState = {
        status: "error",
        key,
        items: [],
        compatible: new Set(),
        error: safeMessage(error, "node list failed"),
        recommendedId: "",
        reason: "",
      };
    }
    if (store.draft.step === 3 || store.draft.step === 4) render();
  }

  function selectedNodeView() {
    if (nodesState.status !== "ok") return null;
    return (
      nodesState.items
        .map(nodeView)
        .find((view) => view.nodeId === store.draft.selectedNodeId) || null
    );
  }

  function nodeSelectionReady() {
    if (!harnessSelected()) return false;
    const view = selectedNodeView();
    return Boolean(view && !view.disabled);
  }

  function harnessRequiredError() {
    return T("wizardHarnessRequired");
  }

  function nodeNoneError() {
    return `${T("wizardNodeNoneBlocked")} ${harnessGuidanceText()}`;
  }

  function selectNode(nodeId) {
    const { draft } = store;
    const id = typeof nodeId === "string" ? nodeId : "";
    if (!id) return;
    const views = nodesState.items.map(nodeView);
    const view = views.find((item) => item.nodeId === id);
    if (!view || view.disabled) return;
    draft.selectedNodeId = id;
    draft.execution.nodeId = id;
    ui.stepError = "";
    markChanged();
    saveNow();
    render();
  }

  function updateExecutionField(field, value) {
    const { draft } = store;
    if (!["harness", "mode", "capabilityRef", "sopRef", "nodeId"].includes(field)) return;
    const before = (draft.execution || {})[field];
    const nextValue = typeof value === "string" ? value.trim() : "";
    draft.execution = { ...(draft.execution || {}), [field]: nextValue };
    if (field === "harness") {
      // Selecting a harness is an explicit user choice (only this marker allows
      // the choice to survive in a saved/restored draft).
      draft.execution.harnessExplicit = Boolean(nextValue);
      draft.execution.harnessSource = nextValue ? "explicit" : "";
      const tool = projectTools.find((item) => item.value === nextValue);
      if (tool?.readOnly) draft.execution.mode = "READ_ONLY";
      else if (projectTools.find((item) => item.value === before)?.readOnly) {
        draft.execution.mode = "MANAGED_WRITE";
      }
    }
    if (field === "harness" || field === "mode") {
      draft.selectedNodeId = "";
      draft.execution.nodeId = "";
      nodesState = {
        ...nodesState,
        status: "idle",
        key: "",
        items: [],
        compatible: new Set(),
        recommendedId: "",
        reason: "",
      };
    }
    if (before !== nextValue || field === "harness") {
      draft.confirmCreate = false;
      clearCreateError(createState);
      ui.stepError = "";
      scheduleSave();
      rebuildPreflight();
      if (field === "harness") {
        if (nextValue) {
          saveNow();
          return loadNodes({ force: true });
        } else {
          saveNow();
          if (draft.step === 3 || draft.step === 4) render();
        }
      } else if (field === "mode") {
        if (harnessSelected()) loadNodes({ force: true });
        else if (draft.step === 3 || draft.step === 4) render();
      }
    }
  }

  function resetNodeSelection() {
    const { draft } = store;
    nodesState = {
      status: "idle",
      key: "",
      items: [],
      compatible: new Set(),
      error: "",
      recommendedId: "",
      reason: "HARNESS_REQUIRED",
    };
    draft.selectedNodeId = "";
    if (draft.execution) draft.execution.nodeId = "";
  }

  function retryNodes() {
    nodesState = { ...nodesState, status: "idle", key: "" };
    return loadNodes({ force: true });
  }

  return {
    harnessSelected,
    loadNodes,
    nodeSelectionReady,
    updateExecutionField,
    harnessRequiredError,
    nodeNoneError,
    resetNodeSelection,
    harnessValue,
    harnessOptions,
    recordProjectTools,
    get projectNodes() { return projectNodes; },
    get projectTools() { return projectTools; },
    harnessGuidanceText,
    nodeView,
    selectedNodeView,
    selectNode,
    retryNodes,
    get nodesState() { return nodesState; },
  };
}
