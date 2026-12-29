// Select approvals and submit validated, idempotent decisions.

import { byId } from "../core/dom.js";
import { safeDeepLinkId } from "../core/format.js";
import { clearSubmittedReviewComments } from "../core/review.js";
import {
  upperCode, isServerChoice, approvalGovernance, normalizeDecisionReason,
  decisionRequestBody, decisionIdempotencyKey, mapDecisionError, DECISION_REASON_MAX,
} from "../core/workbench.js";
import { wbApprovalRawList, wbDecisionErrorText } from "../panels/approval-detail.js";
import { wbFocusNode, wbStateText, wbChoiceText, wbChoiceBaseText, wbKindText } from "../panels/common.js";
import { reviewAnnotationError } from "../review/context.js";
import { safeErrorText } from "../shell/dom.js";
import { t } from "../shell/language.js";
import { uncertainWrite } from "./acceptance.js";
import { replaceUrl } from "../shell/url.js";

function detailLoadErrorCode(result) {
  if (result && result.code) return String(result.code);
  const message = String((result && result.error) || "");
  if (/404|NOT_FOUND|not found/i.test(message)) return "NOT_FOUND";
  return "LOAD_FAILED";
}

export { detailLoadErrorCode };

export function createApprovalActions({
  acceptance, workbenchTask, getWorkbench, readWorkspace, renderWorkbench, bridge,
  refreshStateFromBridge, selectWorkspaceApproval, workspaceUrl, invalidateWorkspace,
  loadWorkspacePanels, updateWorkspace, wbCurrentApprovalDetail,
  reviewDecisionAnnotationsFor, refreshWorkbenchAfterMutation, reviewDecisionBatchFor,
  scenarioLabelFor, openConfirmDialog,
}) {
  async function selectWorkbenchApproval(rawId) {
    const task = workbenchTask();
    if (!task) return;
    const id = safeDeepLinkId(String(rawId || ""));
    if (!id) return;
    if (getWorkbench().decision.inFlight) return;
    const retryingSameTarget = Boolean(
      getWorkbench().approvalSelectError && getWorkbench().approvalSelectError.targetId === id
    );
    const known =
      wbApprovalRawList(task).some((item) => item.approvalId === id) ||
      (readWorkspace().currentApproval && readWorkspace().currentApproval.approvalId === id) ||
      retryingSameTarget;
    if (!known) {
      getWorkbench().selectedApprovalId = id;
      getWorkbench().approvalSelectError = {
        targetId: id,
        code: "NOT_FOUND",
        message: t("wbApprovalDetailError"),
      };
      getWorkbench().approvalLoading = "";
      renderWorkbench();
      return;
    }
    getWorkbench().selectedApprovalId = id;
    getWorkbench().approvalLoading = id;
    getWorkbench().approvalSelectError = null;
    if (getWorkbench().decision.approvalId !== id) {
      getWorkbench().decision = {
        approvalId: id,
        choice: "",
        inFlight: false,
        error: null,
        notice: null,
        requestSeq: getWorkbench().decision.requestSeq,
      };
    }
    renderWorkbench();
    let result;
    try {
      result = await bridge.openApproval(id);
    } catch (error) {
      result = { ok: false, error: safeErrorText(error, "wbApprovalDetailError"), code: "" };
    }
    getWorkbench().approvalLoading = "";
    if (!result || result.ok === false) {
      // Keep the target id selected so the error + Retry stay visible while the
      // detail is unavailable (persistent 503, failed row-select, retry failure)
      // instead of falling back to "Select an approval…".
      getWorkbench().selectedApprovalId = id;
      getWorkbench().approvalSelectError = {
        targetId: id,
        code: detailLoadErrorCode(result),
        message: (result && result.error) || t("wbApprovalDetailError"),
      };
      refreshStateFromBridge();
      renderWorkbench();
      return;
    }
    refreshStateFromBridge();
    const activeTask = workbenchTask();
    if (readWorkspace().workspace && activeTask) {
      selectWorkspaceApproval(id);
      replaceUrl(workspaceUrl(activeTask.taskId, id, "approvals"));
    }
    invalidateWorkspace();
    await loadWorkspacePanels({ force: true });
    updateWorkspace({ force: true });
    const detail = byId("consoleApprovalDetail");
    if (detail && typeof detail.focus === "function") detail.focus({ preventScroll: true });
  }

  async function submitWorkbenchDecision(rawChoice, options = {}) {
    const quiet = options.quiet === true;
    const task = workbenchTask();
    const approval = wbCurrentApprovalDetail(task);
    if (!task || !approval) return { ok: false, code: "NO_APPROVAL", message: t("confirmErrorGeneric"), stale: false };
    if (getWorkbench().decision.inFlight) return { ok: false, code: "IN_FLIGHT", message: t("confirmErrorGeneric"), stale: false };
    const approvalId = approval.approvalId;
    const choice = upperCode(rawChoice, 32);
    if (!choice || !isServerChoice(approval, choice)) {
      getWorkbench().decision = {
        ...getWorkbench().decision,
        approvalId,
        choice,
        inFlight: false,
        notice: null,
        error: {
          code: "INVALID_REQUEST",
          key: "wbErrorInvalidRequest",
          params: { message: "choice is not provided by the server" },
        },
      };
      renderWorkbench();
      if (!quiet) wbFocusNode("consoleDecisionError");
      return {
        ok: false,
        code: "INVALID_REQUEST",
        message: wbDecisionErrorText({ code: "INVALID_REQUEST", key: "wbErrorInvalidRequest", params: { message: "choice is not provided by the server" } }),
        stale: false,
      };
    }
    const gov = approvalGovernance(approval, {
      task,
      actor: readWorkspace().actor,
      now: Date.now(),
    });
    if (!gov || !gov.canDecide) {
      let error;
      if (gov && gov.selfApproval) {
        error = { code: "SELF_APPROVAL_FORBIDDEN", key: "wbErrorSelfApproval", params: {} };
      } else if (gov && gov.actorAlreadyDecided) {
        error = { code: "APPROVAL_ALREADY_DECIDED", key: "wbErrorAlreadyDecided", params: {} };
      } else {
        error = {
          code: (gov && gov.denialCode) || "NOT_EXECUTABLE",
          key: "wbErrorNotExecutable",
          params: {
            state: wbStateText(gov ? gov.effectiveState : "UNKNOWN"),
            executable: String(Boolean(gov && gov.executable)),
          },
        };
      }
      getWorkbench().decision = {
        ...getWorkbench().decision,
        approvalId,
        choice,
        inFlight: false,
        notice: null,
        error,
      };
      renderWorkbench();
      if (!quiet) wbFocusNode("consoleDecisionError");
      return { ok: false, code: error.code || "NOT_EXECUTABLE", message: wbDecisionErrorText(error), stale: false };
    }
    // Stage 7B: optional reviewer reason (already composed by the caller or the
    // veto confirm field). Never truncate silently: over-limit blocks the POST.
    const reasonNormalized = normalizeDecisionReason(options.reason === undefined ? "" : options.reason);
    if (reasonNormalized.tooLong) {
      const error = {
        code: "REASON_TOO_LONG",
        key: "wbErrorReasonTooLong",
        params: { count: reasonNormalized.length, max: reasonNormalized.max },
      };
      getWorkbench().decision = {
        ...getWorkbench().decision,
        approvalId,
        choice,
        inFlight: false,
        notice: null,
        error,
      };
      renderWorkbench();
      if (!quiet) wbFocusNode("consoleDecisionError");
      return {
        ok: false,
        code: "REASON_TOO_LONG",
        message: wbDecisionErrorText(error),
        stale: false,
      };
    }
    // Stage 15 / 5B v0: unresolved non-empty line comments travel as the pinned
    // annotations[] with this A3 decision. Validate/preflight locally first; a
    // failure blocks the POST (no partial save, no silent drop) and the drafts
    // remain session-only until a successful server-confirmed decision.
    const annotationPlan = reviewDecisionAnnotationsFor(task, approval);
    if (!annotationPlan || annotationPlan.ok === false) {
      const annotationError = reviewAnnotationError(annotationPlan);
      getWorkbench().decision = {
        ...getWorkbench().decision,
        approvalId,
        choice,
        inFlight: false,
        notice: null,
        error: annotationError,
        requestSeq: getWorkbench().decision.requestSeq,
      };
      renderWorkbench();
      if (!quiet) wbFocusNode("consoleDecisionError");
      return {
        ok: false,
        code: annotationError.code,
        message: wbDecisionErrorText(annotationError),
        stale: false,
      };
    }
    const body = decisionRequestBody(approval, choice, reasonNormalized.text, annotationPlan.annotations);
    const idempotencyKey = decisionIdempotencyKey(approval, choice);
    if (!body || !idempotencyKey) return { ok: false, code: "INVALID_REQUEST", message: t("confirmErrorGeneric"), stale: false };
    const review = acceptance.decision(task, approval);
    if (review?.blocked || (review && choice === "ACCEPT" && !review.complete)) {
      const error = { code: "ACCEPTANCE_NOT_READY", key: review.blocked || "reportReview", params: {} };
      getWorkbench().decision = { ...getWorkbench().decision, approvalId, choice, notice: null, error };
      renderWorkbench();
      return { ok: false, code: error.code, message: t(error.key), stale: Boolean(review.blocked) };
    }
    if (review) {
      Object.assign(body, review.extra);
      acceptance.lockDecision(review);
    }
    const seq = getWorkbench().decision.requestSeq + 1;
    getWorkbench().decision = {
      approvalId,
      choice,
      inFlight: true,
      error: null,
      notice: null,
      requestSeq: seq,
    };
    renderWorkbench();
    if (!quiet) wbFocusNode("consoleDecisionStatus");
    let result;
    try {
      result = await bridge.api(
        review
          ? `/v1/acceptance/approvals/${encodeURIComponent(approvalId)}/decisions`
          : `/v1/approvals/${encodeURIComponent(approvalId)}/decisions`,
        { method: "POST", body, idempotencyKey }
      );
      if (review && !["PENDING", "DECIDED"].includes(result?.approvalState)) {
        throw new Error(t("reportReconciling"));
      }
    } catch (error) {
      const uncertain = review && uncertainWrite(error);
      if (review && !uncertain) acceptance.unlockDecision(review);
      if (seq !== getWorkbench().decision.requestSeq) return { ok: false, code: "STALE_SEQ", message: t("confirmErrorStaleApproval"), stale: true };
      if (review && error.status === 409) review.answers.clear();
      const mapped = uncertain
        ? { code: "OUTCOME_UNKNOWN", key: "reportReconciling", refresh: true }
        : mapDecisionError(error);
      const errorObj = { code: mapped.code, key: mapped.key, params: mapped.params || {} };
      getWorkbench().decision = {
        approvalId,
        choice,
        inFlight: false,
        notice: null,
        error: errorObj,
        requestSeq: seq,
      };
      renderWorkbench();
      if (mapped.refresh) {
        await refreshWorkbenchAfterMutation({ approvalId });
      }
      renderWorkbench();
      if (!quiet) wbFocusNode("consoleDecisionError");
      return {
        ok: false,
        code: mapped.code,
        message: wbDecisionErrorText(errorObj),
        stale: Boolean(mapped.refresh),
      };
    }
    if (seq !== getWorkbench().decision.requestSeq) return { ok: false, code: "STALE_SEQ", message: t("confirmErrorStaleApproval"), stale: true };
    if (review) review.answers.clear();
    const partial = Boolean(result && result.approvalState === "PENDING");
    let notice;
    if (partial) {
      const required = Math.max(1, Math.min(5, Number(result.requiredApprovals ?? approval.requiredApprovals) || 1));
      const count = Math.max(0, Math.trunc(Number(result.decisionCount) || 0));
      const remaining = Number.isFinite(Number(result.approvalsRemaining))
        ? Math.max(0, Math.trunc(Number(result.approvalsRemaining)))
        : Math.max(0, required - count);
      notice = {
        key: "wbDecisionPartial",
        params: { choiceRaw: choice, count, required, remaining },
        partial: true,
      };
    } else {
      notice = {
        key: "wbDecisionAccepted",
        params: {
          choiceRaw: choice,
          phase: result && result.taskPhase ? result.taskPhase : "",
          rev: result && result.taskRev ? result.taskRev : "",
        },
        partial: false,
      };
    }
    // Refresh server state first; keep the in-flight status until the refreshed
    // state is rendered, so the UI never shows an optimistic transition.
    await refreshWorkbenchAfterMutation({ approvalId });
    if (seq !== getWorkbench().decision.requestSeq) return { ok: false, code: "STALE_SEQ", message: t("confirmErrorStaleApproval"), stale: true };
    // Stage 15 / 5B: the decision is now server-confirmed and the refreshed
    // approval carries the persisted annotations. Remove exactly the submitted
    // comments from the 7A session memory so they are no longer presented as
    // "not saved yet"; file-level/resolved/unsubmitted drafts stay session-only.
    // (Before success — in-flight or failed — nothing is cleared and nothing is
    // shown as saved.)
    if (Array.isArray(annotationPlan.commentIds) && annotationPlan.commentIds.length) {
      const cleared = clearSubmittedReviewComments(annotationPlan.memory, annotationPlan.commentIds);
      if (cleared > 0 && annotationPlan.memory) annotationPlan.memory.selection = null;
    }
    // Stage 8: after a server-confirmed decision, auto-open the Decisions history
    // so the recorded choice (and any reason) is visible; the notice stays in the
    // default layer. No optimistic row is ever inserted.
    if (!getWorkbench().disclosures || typeof getWorkbench().disclosures !== "object") getWorkbench().disclosures = {};
    getWorkbench().disclosures[`${approvalId}:decisions`] = true;
    getWorkbench().decision = {
      approvalId,
      choice,
      inFlight: false,
      error: null,
      notice,
      requestSeq: seq,
    };
    renderWorkbench();
    if (!quiet) wbFocusNode("consoleDecisionNotice");
    return { ok: true, notice };
  }

  function openDecisionVetoConfirm(task, gov, raw, choice) {
    if (!task || !gov || !raw || !choice) return Promise.resolve({ confirmed: false });
    const choiceLabel = wbChoiceText(choice);
    const choiceBase = wbChoiceBaseText(choice);
    const destructive = choice === "CANCEL" || choice === "RETURN";
    const kind = String(gov.kind || "").toUpperCase();
    // FINAL RETURN means "send back for revision", not a quorum veto. CANCEL
    // (and CORRECTION non-positive choices) keep the single-approver veto text.
    const finalReturn = kind === "FINAL" && choice === "RETURN";
    const consequences = [
      finalReturn
        ? t("confirmReturnConsequence1")
        : t("confirmVetoConsequence1", { choiceBase, choice: choiceBase, approvalId: gov.approvalId }),
      t("confirmVetoConsequence2"),
      t("confirmVetoConsequence3"),
      kind === "FINAL"
        ? t("confirmVetoConsequenceFinal")
        : kind === "CORRECTION"
          ? t("confirmVetoConsequenceCorrection")
          : "",
    ].filter(Boolean);
    const captured = {
      taskId: String(task.taskId || ""),
      taskRev: String(task.rev || ""),
      approvalId: String(gov.approvalId || ""),
      approvalRev: String(gov.approvalRev || ""),
      boundDigest: String(gov.boundDigest || ""),
    };
    // Stage 7B: optional veto reason prefilled from the review-note batch (full
    // text, never silently truncated; >2000 stays visible and blocks submit).
    const batchReason = reviewDecisionBatchFor(task, gov.approvalId);
    // Stage 16: confirm summary is human (scenario · kind); the raw approval id
    // stays in Technical details / audit fields, never in the confirm default.
    const humanSummary =
      scenarioLabelFor(task).replace(/@[^@]*$/, "").trim() || t("wbDefaultNoScenario");
    return openConfirmDialog(
      {
        title: finalReturn ? t("confirmReturnTitle") : t("confirmVetoTitle", { choiceBase }),
        summary: t("confirmVetoSummary", { summary: humanSummary, kind: wbKindText(gov.kind) }),
        consequences,
        confirmLabel: t("confirmVerbRecord", { choice: choiceLabel }),
        cancelLabel: t("confirmCancel"),
        danger: destructive,
        initialFocus: "auto",
        reason: {
          label: t("confirmDecisionReasonLabel", { max: String(DECISION_REASON_MAX) }),
          hint: t("confirmDecisionReasonHint"),
          required: false,
          maxLength: DECISION_REASON_MAX,
          value: batchReason,
          placeholder: t("confirmDecisionReasonPlaceholder"),
        },
        submitAttrs: {
          "data-confirm-kind": "approval-veto",
          "data-choice": choice,
          "data-destructive": destructive ? "true" : "false",
          "data-confirm-verb": t("confirmVerbRecord", { choice: choiceLabel }),
          "data-reason-max": String(DECISION_REASON_MAX),
        },
      },
      {
        fallbackFocus: "consoleApprovalsTitle",
        staleErrorKey: "confirmErrorStaleApproval",
        refreshHintKey: "confirmErrorRefreshHintApproval",
        isStale: () => {
          const nowTask = workbenchTask();
          const nowRaw = wbCurrentApprovalDetail(nowTask);
          const nowGov = nowRaw
            ? approvalGovernance(nowRaw, { task: nowTask, actor: readWorkspace().actor, now: Date.now() })
            : null;
          if (!nowTask || !nowRaw || !nowGov) return true;
          return (
            String(nowTask.taskId || "") !== captured.taskId ||
            String(nowTask.rev || "") !== captured.taskRev ||
            String(nowGov.approvalId || "") !== captured.approvalId ||
            String(nowGov.approvalRev || "") !== captured.approvalRev ||
            String(nowGov.boundDigest || "") !== captured.boundDigest
          );
        },
        staleRefresh: async () => {
          await refreshWorkbenchAfterMutation({ approvalId: captured.approvalId });
        },
        onConfirm: async (values) => {
          const outcome = await submitWorkbenchDecision(choice, {
            quiet: true,
            reason: (values && values.reason) || "",
          });
          if (outcome && outcome.ok) return { ok: true, notice: outcome.notice };
          if (outcome && outcome.stale) {
            return { ok: false, stale: true, error: outcome.message || t("confirmErrorStaleApproval") };
          }
          return { ok: false, error: (outcome && outcome.message) || t("confirmErrorGeneric") };
        },
        afterClose: () => {
          const target = byId("consoleDecisionNotice") || byId("consoleDecisionError") || byId("consoleApprovalsTitle");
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

  return { selectWorkbenchApproval, openDecisionVetoConfirm, submitWorkbenchDecision };
}
