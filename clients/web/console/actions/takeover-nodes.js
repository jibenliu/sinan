import { singleLine as wbSingleLine } from "../core/workbench.js";
import { safeErrorText } from "../shell/dom.js";

export function createNodeLoader({
  getDraftState, stage3bTaskProject, renderWorkbenchTakeover, bridge, workbenchTask,
}) {
  async function loadStage3bNodes(task, { force = false } = {}) {
    if (!task || !getDraftState()) return;
    const project = stage3bTaskProject(task);
    const nodes = getDraftState().nodes || { status: "idle" };
    if (!force && (nodes.status === "loading" || nodes.status === "ok" || nodes.status === "error") && nodes.projectId === project) return;
    const seq = (getDraftState().nodeSeq || 0) + 1;
    getDraftState().nodeSeq = seq;
    getDraftState().nodes = { ...nodes, status: "loading", projectId: project, error: "", items: nodes.projectId === project ? nodes.items || [] : [] };
    renderWorkbenchTakeover(task);
    let raw;
    try {
      raw = await bridge.api(`/v1/projects/${encodeURIComponent(project)}/nodes`);
    } catch (error) {
      if (seq !== getDraftState().nodeSeq) return;
      getDraftState().nodes = { status: "error", projectId: project, items: [], error: safeErrorText(error, "nodes load failed") };
      const active = workbenchTask();
      if (active) renderWorkbenchTakeover(active);
      return;
    }
    if (seq !== getDraftState().nodeSeq) return;
    const items = (Array.isArray(raw && raw.nodes) ? raw.nodes : [])
      .filter((item) => item && typeof item === "object" && typeof item.nodeId === "string" && item.nodeId)
      .map((item) => ({
        nodeId: wbSingleLine(item.nodeId, 128),
        capabilityRef: item.capabilityRef ? wbSingleLine(item.capabilityRef, 128) : "",
        lastSeen: item.lastSeen ? wbSingleLine(item.lastSeen, 64) : "—",
        online: item.online === true ? true : item.online === false ? false : null,
      }));
    getDraftState().nodes = { status: "ok", projectId: project, items, error: "" };
    const active = workbenchTask();
    if (active) renderWorkbenchTakeover(active);
  }

  return { loadStage3bNodes };
}
