import { goalDerivedFor } from "./goal-draft.js";
import { previewRequirements, previewErrorKey, requirementReview, planReceipt } from "../core/requirement-review.js";
import { el, byId } from "../core/dom.js";
import { normalizeMultilineText, applyCompilerResult } from "../core/goal.js";
import {
  goalRevisionEligibility, buildCompilerRequest, goalDraftSignature, normalizeGoalDraft,
  goalSubmitSpec, goalErrorInfo, clauseLabel, sourceRefLabel, goalSummary,
} from "../core/stage3b.js";
import { singleLine as wbSingleLine } from "../core/workbench.js";
import { wbFocusNode, wbPhaseText } from "../panels/common.js";
import { goalPreflightLabel } from "../panels/goal.js";
import { safeErrorText } from "../shell/dom.js";
import { t } from "../shell/language.js";

function wbGoalErrorText(errorObj) {
  if (!errorObj) return t("wbGoalErrorGeneric");
  return t(errorObj.key || "wbGoalErrorGeneric", errorObj.params || {});
}

function goalConfirmDiffNode(task, draft) {
  const derived = goalDerivedFor(task, draft);
  const diff = derived.diff;
  const wrap = el("div", { className: "ac-confirm-diff", id: "consoleConfirmGoalDiff" });
  wrap.append(el("h3", { className: "ac-confirm-subtitle", text: t("confirmGoalDiffTitle") }));
  if (diff.unchanged) {
    wrap.append(el("p", { className: "ac-wb-hint", id: "consoleConfirmGoalDiffEmpty", text: t("confirmGoalDiffEmpty") }));
    return wrap;
  }
  const rows = [];
  if (diff.instructionChanged) {
    rows.push(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": "instruction" }, text: `${t("wbGoalDiffInstruction")}: ${wbSingleLine(diff.instructionBefore || "—", 80)} → ${wbSingleLine(diff.instructionAfter || "—", 120)}` }));
  }
  for (const [side, titleKey] of [["allow", "wbGoalDiffAllow"], ["deny", "wbGoalDiffDeny"]]) {
    const sd = diff[side];
    if (!sd.count) continue;
    for (const clause of sd.added) rows.push(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": side, "data-change": "added" }, text: `+ ${t(titleKey)}: ${clauseLabel(clause)}` }));
    for (const clause of sd.removed) rows.push(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": side, "data-change": "removed" }, text: `− ${t(titleKey)}: ${clauseLabel(clause)}` }));
    for (const change of sd.changed) rows.push(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": side, "data-change": "changed" }, text: `~ ${t(titleKey)}: ${clauseLabel(change.clause)}` }));
  }
  for (const [key, titleKey] of [["acceptanceRefs", "wbGoalDiffAcceptance"], ["sourceRefs", "wbGoalDiffSources"]]) {
    const rd = diff[key];
    if (!rd.count) continue;
    for (const item of rd.added) rows.push(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": key, "data-change": "added" }, text: `+ ${t(titleKey)}: ${key === "sourceRefs" ? sourceRefLabel(item) : item}` }));
    for (const item of rd.removed) rows.push(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": key, "data-change": "removed" }, text: `− ${t(titleKey)}: ${key === "sourceRefs" ? sourceRefLabel(item) : item}` }));
  }
  if (diff.extrasChanged || diff.sopChanged) rows.push(el("li", { text: t("wbGoalDiffExtrasChanged") }));
  const shown = rows.slice(0, 8);
  wrap.append(el("ul", { className: "ac-confirm-diff-list", id: "consoleConfirmGoalDiffList" }, shown));
  if (rows.length > shown.length) {
    wrap.append(el("p", { className: "ac-wb-hint", text: t("confirmGoalDiffMore", { count: rows.length - shown.length }) }));
  }
  return wrap;
}

export function createGoalActions({
  goalDraftFor, stage3bTaskState, renderWorkbenchGoal, bridge, workbenchTask,
  readWorkspace, refreshGoalDerivedDom, refreshStage3bAfterMutation, getDraftState,
  renderWorkbenchOverview, openConfirmDialog,
}) {
  async function compileGoalCandidate(task) {
    const draft = goalDraftFor(task);
    const per = stage3bTaskState(task).goal;
    if (per.compileInFlight || !goalRevisionEligibility(task).available) return;
    const requirement = normalizeMultilineText(String(draft.requirement || "")).trim();
    if (!requirement) {
      per.compileError = { code: "REQUIREMENT_REQUIRED", key: "wbGoalErrInstructionRequired", params: {} };
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalCompileError");
      return;
    }
    if (requirement.length > 8000 || requirement.includes("\u0000")) {
      per.compileError = { code: "REQUIREMENT_INVALID", key: "wbGoalErrControlChars", params: {} };
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalCompileError");
      return;
    }
    const seq = per.compileSeq + 1;
    per.compileSeq = seq;
    per.compileInFlight = true;
    per.compileError = null;
    renderWorkbenchGoal(task);
    wbFocusNode("consoleGoalCompileStatus");
    const body = buildCompilerRequest(draft.goal, requirement, draft.goal.acceptanceRefs);
    let raw;
    try {
      raw = await bridge.api("/v1/goals/compile", { method: "POST", body });
    } catch (error) {
      if (seq !== per.compileSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return;
      per.compileInFlight = false;
      per.compileError = { code: (error && error.code) || "", key: "wbGoalErrorNetwork", params: { message: safeErrorText(error, "compile failed") } };
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalCompileError");
      return;
    }
    if (seq !== per.compileSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return;
    per.compileInFlight = false;
    const applied = applyCompilerResult(raw, {
      requirement,
      previousGoal: draft.goal,
      baseGoalSent: Boolean(body.baseGoal),
      acceptanceRefs: draft.goal.acceptanceRefs,
      actor: readWorkspace().actor,
    });
    if (!applied.ok) {
      per.compileError = { code: "COMPILE_MALFORMED", key: "wbGoalErrorInvalid", params: { message: applied.message || applied.error || "malformed compiler response" } };
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalCompileError");
      return;
    }
    draft.compileResult = applied;
    draft.compileRequirement = requirement;
    draft.compileDraftSig = goalDraftSignature(draft.goal);
    draft.candidateApplied = false;
    per.compileError = null;
    renderWorkbenchGoal(task);
    wbFocusNode("consoleGoalCandidate");
  }

  function goalDraftMutated(task) {
    const draft = goalDraftFor(task);
    draft.candidateApplied = false;
    draft.jsonDirty = false;
    draft.jsonError = "";
    draft.goal = normalizeGoalDraft(draft.goal) || draft.goal;
    refreshGoalDerivedDom(task);
  }

  async function executeGoalRevision(task, plan) {
    const per = stage3bTaskState(task).goal;
    const draft = goalDraftFor(task);
    if (per.inFlight) return { ok: false, error: t("confirmErrorGeneric"), stale: false };
    const derived = goalDerivedFor(task, draft);
    if (derived.stale || !derived.validation.ok) {
      return {
        ok: false,
        stale: Boolean(derived.stale),
        error: derived.stale
          ? t("wbGoalStale", { baseline: draft.baseline.goalVersion, current: String(task.goalVersion || "") })
          : t(goalPreflightLabel(derived.validation.errors[0] || { code: "GOAL_INVALID" })),
      };
    }
    const spec = plan ? goalSubmitSpec(task, {
      ...draft.goal, sourceRefs: [...draft.goal.sourceRefs, planReceipt(plan)],
    }, draft.reason) : goalSubmitSpec(task, draft.goal, draft.reason);
    if (!spec.body || !spec.key) return { ok: false, error: t("confirmErrorGeneric"), stale: false };
    const seq = per.submitSeq + 1;
    per.submitSeq = seq;
    per.inFlight = true;
    per.error = null;
    per.notice = null;
    renderWorkbenchGoal(task);
    let result;
    try {
      result = await bridge.api(`/v1/tasks/${encodeURIComponent(task.taskId)}/goals`, {
        method: "POST",
        body: spec.body,
        idempotencyKey: spec.key,
      });
    } catch (error) {
      if (seq !== per.submitSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
      const mapped = goalErrorInfo(error);
      const errorObj = { code: mapped.code, key: mapped.key, params: mapped.params };
      per.inFlight = false;
      per.error = errorObj;
      renderWorkbenchGoal(task);
      if (mapped.refresh) {
        await refreshStage3bAfterMutation({ reloadExtras: false });
        if (seq === per.submitSeq) renderWorkbenchGoal(task);
      }
      return { ok: false, code: mapped.code, message: wbGoalErrorText(errorObj), stale: Boolean(mapped.refresh) };
    }
    if (seq !== per.submitSeq || !workbenchTask() || workbenchTask().taskId !== task.taskId) return { ok: false, error: t("confirmErrorStale"), stale: true };
    const notice = {
      goalVersion: result && result.goalVersion !== undefined ? String(result.goalVersion) : "?",
      taskRev: result && result.taskRev !== undefined ? String(result.taskRev) : "?",
      phase: result && result.phase ? wbPhaseText(result.phase) : "?",
      commandId: result && result.commandId ? String(result.commandId) : "?",
    };
    await refreshStage3bAfterMutation({ reloadExtras: true });
    if (seq !== per.submitSeq) return { ok: false, error: t("confirmErrorStale"), stale: true };
    if (getDraftState() && getDraftState().drafts) delete getDraftState().drafts[task.taskId];
    per.inFlight = false;
    per.error = null;
    per.notice = {
      key: "wbGoalNotice",
      params: { goalVersion: notice.goalVersion, taskRev: notice.taskRev, commandId: notice.commandId },
      phaseRaw: result && result.phase ? String(result.phase) : "",
    };
    const activeTask = workbenchTask();
    if (activeTask) {
      renderWorkbenchGoal(activeTask);
      renderWorkbenchOverview(activeTask);
    }
    return { ok: true, notice: per.notice };
  }

  async function openGoalConfirm(task) {
    if (!task) return Promise.resolve({ confirmed: false });
    const per = stage3bTaskState(task).goal;
    if (per.inFlight) return Promise.resolve({ confirmed: false });
    const draft = goalDraftFor(task);
    const derived = goalDerivedFor(task, draft);
    if (derived.stale || !derived.validation.ok) {
      renderWorkbenchGoal(task);
      const target = byId("consoleGoalPreflight") || byId("consoleGoalStale");
      if (target && typeof target.focus === "function") {
        try {
          target.focus({ preventScroll: true });
        } catch {
          // Best-effort.
        }
      }
      return Promise.resolve({ confirmed: false });
    }
    const summary = goalSummary(task);
    const currentVersion = String(summary.goalVersion || task.goalVersion || "?");
    const nextVersion = /^\d+$/.test(currentVersion) ? String(Number(currentVersion) + 1) : "next";
    const captured = { taskId: task.taskId, rev: String(task.rev || ""), goalVersion: String(task.goalVersion || "") };
    const signature = JSON.stringify([goalDraftSignature(draft.goal), draft.reason]);
    const changed = (now) => {
      if (!now || now.taskId !== captured.taskId || String(now.rev) !== captured.rev ||
          String(now.goalVersion) !== captured.goalVersion) return true;
      const current = goalDraftFor(now);
      return JSON.stringify([goalDraftSignature(current.goal), current.reason]) !== signature;
    };
    let plan;
    if (task.requirementReview?.checks) {
      per.inFlight = true;
      per.error = null;
      renderWorkbenchGoal(task);
      try {
        plan = await previewRequirements(bridge, draft.goal.instructionRef, task.requirementReview.checks);
      } catch (error) {
        per.error = { key: previewErrorKey(error), params: {} };
      } finally {
        per.inFlight = false;
      }
      const now = workbenchTask();
      const stale = changed(now);
      if (stale) per.error = { key: "confirmErrorStale", params: {} };
      if (now?.taskId === task.taskId) renderWorkbenchGoal(now);
      if (!plan || stale) return { confirmed: false };
    }
    const diffNode = goalConfirmDiffNode(task, draft);
    if (plan) diffNode.append(requirementReview(t, plan, draft.goal.instructionRef, true));
    const reasonEcho = el("p", {
      className: "ac-wb-hint",
      id: "consoleConfirmGoalReasonEcho",
      attrs: { "data-has-reason": draft.reason ? "true" : "false" },
      text: draft.reason ? t("confirmGoalReasonEcho", { reason: wbSingleLine(draft.reason, 240) }) : t("confirmGoalReasonEchoEmpty"),
    });
    return openConfirmDialog(
      {
        title: t("confirmGoalTitle"),
        summary: t("confirmGoalSummary", { taskId: task.taskId, current: currentVersion, next: nextVersion }),
        consequences: [t("confirmGoalConsequence1"), t("confirmGoalConsequence2"), t("confirmGoalConsequence3")],
        confirmLabel: t("confirmGoalVerb"),
        cancelLabel: t("confirmCancel"),
        danger: false,
        initialFocus: "auto",
        contentNodes: [diffNode, reasonEcho],
        submitAttrs: {
          "data-confirm-kind": "goal-revision",
          "data-destructive": "false",
          "data-confirm-verb": t("confirmGoalVerb"),
        },
      },
      {
        fallbackFocus: "consoleGoalSubmit",
        isStale: () => {
          const now = workbenchTask();
          if (!now) return true;
          const nowDraft = goalDraftFor(now);
          const nowDerived = goalDerivedFor(now, nowDraft);
          return (
            String(now.taskId || "") !== captured.taskId ||
            String(now.rev || "") !== captured.rev ||
            String(now.goalVersion || "") !== captured.goalVersion ||
            (plan && changed(now)) || Boolean(nowDerived.stale) ||
            !goalRevisionEligibility(now).available
          );
        },
        staleRefresh: async () => {
          await refreshStage3bAfterMutation({ reloadExtras: false });
        },
        onConfirm: async () => {
          if (plan && changed(workbenchTask())) return { ok: false, stale: true, error: t("confirmErrorStale") };
          const outcome = await executeGoalRevision(task, plan);
          if (outcome && outcome.ok) return { ok: true, notice: outcome.notice };
          if (outcome && outcome.stale) return { ok: false, stale: true, error: outcome.error || t("confirmErrorStale") };
          return { ok: false, error: (outcome && outcome.error) || t("confirmErrorGeneric") };
        },
        afterClose: () => {
          const target = byId("consoleGoalNotice") || byId("consoleGoalSubmit") || byId("consoleGoalRevisionTitle");
          if (target && typeof target.focus === "function") {
            try {
              target.focus({ preventScroll: true });
            } catch {
              // Best-effort.
            }
          }
        },
      }
    );
  }

  async function submitGoalRevision(task) {
    return openGoalConfirm(task);
  }

  function applyGoalJson(task) {
    const per = stage3bTaskState(task).goal;
    const draft = goalDraftFor(task);
    const node = byId("consoleGoalJson");
    const raw = node ? String(node.value || "") : draft.jsonText || "";
    let parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (error) {
      draft.jsonError = t("wbGoalJsonInvalid", { message: error.message || "parse error" });
      draft.jsonDirty = true;
      draft.jsonText = raw;
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalJsonError");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      draft.jsonError = t("wbGoalJsonInvalid", { message: "goal must be an object" });
      draft.jsonDirty = true;
      draft.jsonText = raw;
      renderWorkbenchGoal(task);
      wbFocusNode("consoleGoalJsonError");
      return;
    }
    draft.goal = normalizeGoalDraft(parsed);
    draft.jsonDirty = false;
    draft.jsonError = "";
    draft.candidateApplied = false;
    draft.jsonText = JSON.stringify(draft.goal, null, 2);
    renderWorkbenchGoal(task);
    wbFocusNode("consoleGoalJsonError");
  }

  function resetGoalDraft(task) {
    const sb = getDraftState();
    if (!sb) return;
    delete sb.drafts[task.taskId];
    const per = stage3bTaskState(task).goal;
    per.error = null;
    per.notice = null;
    per.compileError = null;
    goalDraftFor(task);
    renderWorkbenchGoal(task);
    wbFocusNode("consoleGoalReason");
  }

  return { goalDraftMutated, compileGoalCandidate, applyGoalJson, resetGoalDraft, openGoalConfirm };
}
