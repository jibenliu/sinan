import { normalizeMultilineText } from "../core/goal.js";
import {
  suggestedRevisionReason, correctionRevisionContext, editableGoalFromTask,
  normalizeGoalDraft, goalDraftSignature, validateGoalDraft, diffGoals,
} from "../core/stage3b.js";
import { t } from "../shell/language.js";

/* ---------------------------------------------------------------- P3 Goal */

function goalSuggestedReason(task) {
  const canonical = suggestedRevisionReason(task);
  const context = correctionRevisionContext(task);
  if (!canonical) return "";
  if (context && context.kind === "REPLAN") return t("wbGoalReasonReplan");
  if (context && context.kind === "REQUEST_REVISION") return t("wbGoalReasonRevision");
  return canonical;
}

function goalReasonDefault(task) {
  const context = correctionRevisionContext(task);
  const hintKey = context
    ? context.kind === "REPLAN"
      ? "wbGoalContextReplan"
      : context.kind === "REQUEST_REVISION"
        ? "wbGoalContextRevision"
        : "wbGoalContextPending"
    : "wbGoalContextNone";
  const params = context && context.approval ? { approvalId: context.approval.approvalId || "—" } : {};
  return { context, hintKey, hintParams: params };
}

function goalDraftStale(task, draft) {
  return Boolean(
    draft &&
      draft.baseline &&
      draft.baseline.goalVersion &&
      String(task.goalVersion || "") &&
      draft.baseline.goalVersion !== String(task.goalVersion || "")
  );
}

function goalDerivedFor(task, draft) {
  const validation = validateGoalDraft(draft.goal, {
    task,
    reason: draft.reason,
    baseline: draft.baseline,
  });
  const diff = diffGoals(editableGoalFromTask(task), draft.goal);
  const stale = goalDraftStale(task, draft);
  const compile = draft.compileResult
    ? {
        result: draft.compileResult,
        requirement: draft.compileRequirement,
        stale:
          normalizeMultilineText(String(draft.requirement || "")).trim() !== draft.compileRequirement ||
          goalDraftSignature(draft.goal) !== draft.compileDraftSig,
      }
    : null;
  return { validation, diff, stale, compile };
}

function derivedCompileStale(task, draft) {
  const derived = goalDerivedFor(task, draft);
  return Boolean(derived.compile && derived.compile.stale);
}

function textValue(value, max = 256) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/\s+/g, " ").trim().slice(0, max);
}

export { textValue, goalDerivedFor, goalDraftStale, derivedCompileStale, goalReasonDefault };

export function createGoalDrafts({ ensureDraftState }) {
  function goalDraftFor(task) {
    const sb = ensureDraftState();
    const taskId = String(task.taskId || "");
    const current = editableGoalFromTask(task) || {
      instructionRef: "",
      allow: [],
      deny: [],
      acceptanceRefs: [],
      sourceRefs: [],
    };
    let draft = sb.drafts[taskId];
    if (!draft) {
      draft = {
        goal: normalizeGoalDraft(current) || { instructionRef: "", allow: [], deny: [], acceptanceRefs: [], sourceRefs: [] },
        reason: goalSuggestedReason(task),
        reasonTouched: false,
        baseline: {
          taskId,
          rev: String(task.rev || ""),
          goalVersion: String(task.goalVersion || ""),
          goalSig: goalDraftSignature(current),
        },
        requirement: typeof current.instructionRef === "string" ? current.instructionRef : "",
        requirementTouched: false,
        jsonOpen: false,
        jsonDirty: false,
        jsonError: "",
        jsonText: JSON.stringify(normalizeGoalDraft(current) || {}, null, 2),
        compileResult: null,
        compileRequirement: "",
        compileDraftSig: "",
        candidateApplied: false,
        clausesOpen: false,
      };
      sb.drafts[taskId] = draft;
    }
    // If the draft is still untouched (equals its baseline) follow server changes.
    const serverSig = goalDraftSignature(current);
    const baselineGoalVersion = String(draft.baseline.goalVersion || "");
    const currentGoalVersion = String(task.goalVersion || "");
    if (baselineGoalVersion !== currentGoalVersion) {
      const currentDraftSig = goalDraftSignature(draft.goal);
      if (currentDraftSig === (draft.baseline.goalSig || baselineGoalVersion + ":initial")) {
        draft.goal = normalizeGoalDraft(current) || draft.goal;
        draft.baseline = { taskId, rev: String(task.rev || ""), goalVersion: currentGoalVersion, goalSig: serverSig };
        draft.jsonDirty = false;
        draft.jsonText = JSON.stringify(draft.goal, null, 2);
      }
    }
    if (!draft.reasonTouched) draft.reason = goalSuggestedReason(task);
    if (!draft.requirementTouched) draft.requirement = typeof draft.goal.instructionRef === "string" ? draft.goal.instructionRef : "";
    if (!draft.jsonDirty) draft.jsonText = JSON.stringify(draft.goal, null, 2);
    return draft;
  }

  return { goalDraftFor };
}
