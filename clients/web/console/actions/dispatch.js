// Route task controls, goal revisions and draft edits from delegated DOM events.

import { goalDerivedFor, derivedCompileStale } from "./goal-draft.js";
import { byId } from "../core/dom.js";
import { newClause, normalizeGoalDraft, goalDraftSignature, STEER_MAX_LENGTH } from "../core/stage3b.js";
import { wbFocusNode } from "../panels/common.js";
import { t } from "../shell/language.js";

/* --------------------------------------------------- Stage 3B orchestration */

const STAGE3B_ACTIONS = new Set([
  "goal-add-clause",
  "goal-remove-clause",
  "goal-add-ref",
  "goal-remove-ref",
  "goal-compile",
  "goal-apply-candidate",
  "goal-apply-json",
  "goal-reset",
  "goal-submit",
  "control-open",
  "control-retry",
  "steer-send",
  "takeover-refresh-nodes",
  "takeover-review",
]);

export { STAGE3B_ACTIONS };

export function createTaskHandlers({
  readWorkspace, workbenchTask, ensureDraftState, getDraftState, renderWorkbenchGoal,
  renderWorkbenchControls, renderWorkbenchSteer, renderWorkbenchTakeover, goalDraftFor,
  goalDraftMutated, compileGoalCandidate, stage3bTaskState, applyGoalJson, resetGoalDraft,
  openGoalConfirm, openControlConfirmDialog, openSteerConfirm, loadStage3bNodes,
  openTakeoverConfirm, refreshGoalDerivedDom, getWorkbench,
}) {
  function renderWorkbenchStage3b() {
    const state = readWorkspace();
    const task = workbenchTask();
    const valid = Boolean(
      task && state.workspace && !state.workspace.invalid && !state.workspace.error && !state.createMode
    );
    const ids = ["consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"];
    ensureDraftState();
    if (!valid) {
      for (const id of ids) {
        const node = byId(id);
        if (!node) continue;
        node.hidden = true;
        if (node.childElementCount) node.replaceChildren();
      }
      getDraftState().sectionKeys = { goal: "", controls: "", steer: "", takeover: "" };
      return;
    }
    renderWorkbenchGoal(task);
    renderWorkbenchControls(task);
    renderWorkbenchSteer(task);
    renderWorkbenchTakeover(task);
  }

  function handleStage3bAction(actionEl) {
    const action = actionEl.getAttribute("data-wb-action");
    const task = workbenchTask();
    if (!task || !STAGE3B_ACTIONS.has(action)) return;
    if (action === "goal-add-clause") {
      const side = actionEl.getAttribute("data-side") === "deny" ? "deny" : "allow";
      const draft = goalDraftFor(task);
      draft.goal[side].push(newClause(side, draft.goal[side].length));
      goalDraftMutated(task);
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalAllowRows");
      return;
    }
    if (action === "goal-remove-clause") {
      const side = actionEl.getAttribute("data-side") === "deny" ? "deny" : "allow";
      const index = Number(actionEl.getAttribute("data-index"));
      const draft = goalDraftFor(task);
      if (Number.isInteger(index) && index >= 0 && index < draft.goal[side].length) {
        draft.goal[side].splice(index, 1);
        goalDraftMutated(task);
        renderWorkbenchGoal(task);
        wbFocusNode(side === "deny" ? "consoleGoalDenyRows" : "consoleGoalAllowRows");
      }
      return;
    }
    if (action === "goal-add-ref") {
      const kind = actionEl.getAttribute("data-kind") === "source" ? "source" : "acceptance";
      const draft = goalDraftFor(task);
      if (kind === "source") draft.goal.sourceRefs.push({ ref: "", locator: "" });
      else draft.goal.acceptanceRefs.push("");
      goalDraftMutated(task);
      renderWorkbenchGoal(task);
      wbFocusNode(kind === "source" ? "consoleGoalSourceRows" : "consoleGoalAcceptanceRows");
      return;
    }
    if (action === "goal-remove-ref") {
      const kind = actionEl.getAttribute("data-kind") === "source" ? "source" : "acceptance";
      const index = Number(actionEl.getAttribute("data-index"));
      const draft = goalDraftFor(task);
      const list = kind === "source" ? draft.goal.sourceRefs : draft.goal.acceptanceRefs;
      if (Number.isInteger(index) && index >= 0 && index < list.length) {
        list.splice(index, 1);
        goalDraftMutated(task);
        renderWorkbenchGoal(task);
        wbFocusNode(kind === "source" ? "consoleGoalSourceRows" : "consoleGoalAcceptanceRows");
      }
      return;
    }
    if (action === "goal-compile") return void compileGoalCandidate(task);
    if (action === "goal-apply-candidate") {
      const draft = goalDraftFor(task);
      const derived = goalDerivedFor(task, draft);
      if (!draft.compileResult || (derived.compile && derived.compile.stale)) {
        const per = stage3bTaskState(task).goal;
        per.compileError = { code: "CANDIDATE_STALE", key: "wbGoalCandidateStale", params: {} };
        renderWorkbenchGoal(task);
        wbFocusNode("consoleGoalCompileError");
        return;
      }
      draft.goal = normalizeGoalDraft(draft.compileResult.goal) || draft.goal;
      // Stage 6C P1: the applied draft now equals the compiled candidate, so the
      // stale signature must follow the applied draft (otherwise Apply marks the
      // candidate stale immediately and disables Apply).
      draft.compileDraftSig = goalDraftSignature(draft.goal);
      draft.candidateApplied = true;
      draft.jsonDirty = false;
      draft.jsonError = "";
      draft.jsonText = JSON.stringify(draft.goal, null, 2);
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalDiff");
      return;
    }
    if (action === "goal-apply-json") return void applyGoalJson(task);
    if (action === "goal-reset") {
      const per = stage3bTaskState(task).goal;
      if (per.inFlight) return;
      resetGoalDraft(task);
      return;
    }
    if (action === "goal-submit") return void openGoalConfirm(task);
    if (action === "control-open") return void openControlConfirmDialog(task, actionEl.getAttribute("data-control-kind"), { retry: false });
    if (action === "control-retry") return void openControlConfirmDialog(task, actionEl.getAttribute("data-control-kind"), { retry: true });
    if (action === "steer-send") return void openSteerConfirm(task);
    if (action === "takeover-refresh-nodes") return void loadStage3bNodes(task, { force: true });
    if (action === "takeover-review") return void openTakeoverConfirm(task);
  }

  function onStage3bInput(event) {
    const target = event.target;
    if (!target || !getDraftState()) return false;
    const task = workbenchTask();
    if (!task) return false;
    // Goal reason/instruction/requirement/JSON.
    if (target.id === "consoleGoalReason") {
      const draft = goalDraftFor(task);
      draft.reason = String(target.value || "");
      draft.reasonTouched = true;
      refreshGoalDerivedDom(task);
      return true;
    }
    if (target.id === "consoleGoalInstruction") {
      const draft = goalDraftFor(task);
      draft.goal.instructionRef = String(target.value || "");
      goalDraftMutated(task);
      return true;
    }
    if (target.id === "consoleGoalRequirement") {
      const draft = goalDraftFor(task);
      draft.requirement = String(target.value || "");
      draft.requirementTouched = true;
      const count = byId("consoleGoalRequirementCount");
      if (count) count.textContent = `${draft.requirement.length} / 8000`;
      const stale = byId("consoleGoalCandidateStale");
      if (stale && draft.compileResult) stale.hidden = !derivedCompileStale(task, draft);
      return true;
    }
    if (target.id === "consoleGoalJson") {
      const draft = goalDraftFor(task);
      draft.jsonText = String(target.value || "");
      draft.jsonDirty = true;
      return true;
    }
    // Clause fields.
    const clauseRow = target.closest ? target.closest("[data-goal-clause]") : null;
    if (clauseRow && target.getAttribute("data-goal-field")) {
      const side = clauseRow.getAttribute("data-side") === "deny" ? "deny" : "allow";
      const index = Number(clauseRow.getAttribute("data-index"));
      const field = target.getAttribute("data-goal-field");
      const draft = goalDraftFor(task);
      const clause = draft.goal[side][index];
      if (!clause) return false;
      const value = String(target.value ?? "");
      if (field === "conditions") {
        clause.conditions = value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
      } else if (field === "exceptions") {
        clause.exceptions = value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
      } else if (["objectRef", "action", "subject", "phase", "verification"].includes(field)) {
        clause[field] = value;
      }
      goalDraftMutated(task);
      return true;
    }
    // Refs.
    if (target.getAttribute && target.getAttribute("data-goal-ref") === "acceptance") {
      const index = Number(target.getAttribute("data-index"));
      const draft = goalDraftFor(task);
      if (Number.isInteger(index)) draft.goal.acceptanceRefs[index] = String(target.value || "");
      goalDraftMutated(task);
      return true;
    }
    if (target.getAttribute && target.getAttribute("data-goal-ref") === "source") {
      const index = Number(target.getAttribute("data-index"));
      const draft = goalDraftFor(task);
      if (Number.isInteger(index)) {
        const current = draft.goal.sourceRefs[index] || { ref: "" };
        current.ref = String(target.value || "");
        draft.goal.sourceRefs[index] = current;
      }
      goalDraftMutated(task);
      return true;
    }
    if (target.getAttribute && target.getAttribute("data-goal-ref-locator") === "source") {
      const index = Number(target.getAttribute("data-index"));
      const draft = goalDraftFor(task);
      if (Number.isInteger(index)) {
        const current = draft.goal.sourceRefs[index] || { ref: "" };
        const locator = String(target.value || "").trim();
        if (locator) current.locator = locator;
        else delete current.locator;
        draft.goal.sourceRefs[index] = current;
      }
      goalDraftMutated(task);
      return true;
    }
    // Steer.
    if (target.id === "consoleSteerInput") {
      const per = stage3bTaskState(task).steer;
      per.instruction = String(target.value || "");
      per.touched = true;
      per.validationText = "";
      per.error = null;
      const count = byId("consoleSteerCharCount");
      if (count) count.textContent = t("wbSteerCharCount", { count: String(per.instruction).length, max: STEER_MAX_LENGTH });
      const validation = byId("consoleSteerValidation");
      if (validation) validation.textContent = "";
      const errNode = byId("consoleSteerError");
      if (errNode) errNode.remove();
      return true;
    }
    return false;
  }

  function onStage3bChange(event) {
    const target = event.target;
    if (!target || !getDraftState()) return;
    const task = workbenchTask();
    if (!task) return;
    if (target.id === "consoleGoalReason" || target.id === "consoleGoalInstruction" || target.id === "consoleGoalRequirement" || target.id === "consoleSteerInput") {
      // Refresh derived summary/diff/preflight after edits without clobbering the
      // input's focus (the value already lives in state).
      refreshGoalDerivedDom(task);
    }
  }

  function onStage3bToggle(event) {
    const wb = getWorkbench();
    const target = event.target;
    if (!target) return;
    const task = workbenchTask();
    if (!task) return;
    if (target.id === "consoleGoalJsonDrawer") {
      const draft = goalDraftFor(task);
      draft.jsonOpen = Boolean(target.open);
      return;
    }
    if (target.id === "consoleGoalAdvancedClauses") {
      const draft = goalDraftFor(task);
      draft.clausesOpen = Boolean(target.open);
      return;
    }
    if (target.id === "consoleGoalCurrentDetails") {
      if (!wb.disclosures || typeof wb.disclosures !== "object") wb.disclosures = {};
      wb.disclosures["goal-current"] = Boolean(target.open);
      return;
    }
  }

  return { onStage3bToggle, renderWorkbenchStage3b, handleStage3bAction, onStage3bInput, onStage3bChange };
}
