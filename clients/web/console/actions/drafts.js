// Own per-task goal, control, steer and takeover drafts independently of bridge snapshots.

function newStage3bState(prev = null, { keepDrafts = false } = {}) {
  return {
    drafts: keepDrafts && prev && prev.drafts ? { ...prev.drafts } : {},
    perTask: {},
    activeTaskId: "",
    nodes: prev && prev.nodes ? { ...prev.nodes } : { status: "idle", projectId: "", items: [], error: "" },
    nodeSeq: prev ? prev.nodeSeq || 0 : 0,
    sectionKeys: { goal: "", controls: "", steer: "", takeover: "" },
  };
}

export { newStage3bState };

export function createTaskDrafts({ readWorkspace }) {
  let draftState = null;

  function getDraftState() {
    return draftState;
  }

  function ensureDraftState() {
    if (!draftState) draftState = newStage3bState();
    return draftState;
  }

  function rememberTaskPanel(section, signature) {
    ensureDraftState().sectionKeys[section] = signature;
  }

  function reconcileTakeoverTarget(task, otherNodes) {
    const per = stage3bTaskState(task).takeover;
    const validTargets = new Set(otherNodes.filter((node) => node.selectable).map((node) => node.nodeId));
    if (per.target && !validTargets.has(per.target)) per.target = "";
  }

  function stage3bTaskState(task) {
    const sb = ensureDraftState();
    const base = task ? String(task.taskId || "") : "";
    const id = base || "__none__";
    if (!sb.perTask[id]) {
      sb.perTask[id] = {
        goal: { inFlight: false, error: null, notice: null, compileInFlight: false, compileError: null, compileSeq: 0, submitSeq: 0 },
        control: { pending: null, reason: "", reasonTouched: false, inFlight: false, error: null, notice: null, requestSeq: 0 },
        steer: { instruction: "", touched: false, inFlight: false, error: null, notice: null, attempt: null, serial: 0, requestSeq: 0 },
        takeover: { target: "", reason: "", touched: false, confirmOpen: false, checkbox: false, inFlight: false, error: null, notice: null, attempt: null, serial: 0, requestSeq: 0, pending: null },
      };
    }
    sb.activeTaskId = base;
    return sb.perTask[id];
  }

  function stage3bTaskProject(task) {
    const state = readWorkspace();
    if (task && typeof task.projectId === "string" && task.projectId) return task.projectId;
    return state.project || "P9";
  }

  return {
    getDraftState, ensureDraftState, stage3bTaskState, rememberTaskPanel,
    stage3bTaskProject, reconcileTakeoverTarget,
  };
}
