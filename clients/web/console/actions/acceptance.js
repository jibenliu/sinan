import { byId, el } from "../core/dom.js";
import { uiButton } from "../core/ui.js";
import { reportContent, reportLink } from "../panels/acceptance.js";
import { safeErrorText } from "../shell/dom.js";
import { locale, t } from "../shell/language.js";

function isContractTask(task, approval) {
  return Boolean((task?.acceptanceMode && task.acceptanceMode !== "LEGACY") ||
    approval?.boundFacts?.attemptId || approval?.boundFacts?.contractDigest);
}

export function uncertainWrite(error) {
  return !error.status || error.status === 408 || error.status >= 500;
}

// Q1 / A3 expose decimal strings. The acceptance endpoints use JSON integers.
function revisionNumber(value) {
  if (!/^[0-9]+$/.test(String(value)) || !Number.isSafeInteger(Number(value))) return null;
  return Number(value);
}

// Resolve each check within its own criterion. Two criteria may share an instance name.
function withChecks(data) {
  const byCriterion = new Map();
  for (const row of data.attempt?.checks || []) {
    if (!byCriterion.has(row.criterionId)) byCriterion.set(row.criterionId, new Map());
    byCriterion.get(row.criterionId).set(`${row.checkId}/${row.instanceId}`, row);
  }
  const criteria = data.criteria.map((item) => ({
    ...item,
    checks: item.checks.map((key) => {
      if (typeof key !== "string") return key;
      return byCriterion.get(item.criterionId)?.get(key)
        || { checkId: key, status: "UNKNOWN", reasonCode: "MISSING_CHECK" };
    }),
  }));
  return { ...data, taskRev: revisionNumber(data.taskRev), criteria };
}

// Only the live, matching projection may supply bindings for a decision.
// Never turn a historical report, a missing field, or a PASS alone into permission.
function decisionBlock(task, approval, data, historical) {
  if (historical) return "reportHistorical";
  if (!data || data.taskRev !== revisionNumber(task.rev) || data.taskRev !== revisionNumber(approval.taskRev) ||
      approval.taskId !== task.taskId || !revisionNumber(approval.approvalRev) || !approval.boundDigest) return "reportStale";
  if (data.canDecide !== true) return "reportReadOnly";
  if (approval.kind === "CORRECTION") return "";
  const attempt = data.attempt;
  const facts = approval.boundFacts;
  if (approval.kind !== "FINAL" || !attempt || !facts || !attempt.reportDigest ||
      facts.attemptId !== attempt.attemptId || facts.contractDigest !== data.contractDigest ||
      facts.reportDigest !== attempt.reportDigest) return "reportStale";
  for (const field of ["runId", "candidateDigest", "verificationPlanDigest"]) {
    if (facts[field] && facts[field] !== attempt[field]) return "reportStale";
  }
  const required = data.contract.criteria.filter((item) => item.required);
  const complete = required.length && required.every((spec) => {
    const row = data.criteria.find((item) => item.criterionId === spec.id);
    return row?.status === "PASS" && row.checks.length && row.checks.every((check) => check.status === "PASS");
  });
  if (!complete || attempt.state !== "CLOSED" || attempt.outcome !== "PASS" || attempt.eligible !== true ||
      attempt.blockers?.length) return "reportNotEligible";
  return "";
}

function validReport(data, selected) {
  const questions = data?.contract?.reviewQuestions;
  return data?.mode === "ACCEPTANCE_V1" && revisionNumber(data.taskRev) && data.contractDigest &&
    Array.isArray(data.criteria) && data.criteria.every((row) => row?.criterionId && Array.isArray(row.checks)) &&
    Array.isArray(data.contract?.criteria) && data.contract.criteria.every((row) => row?.id && Array.isArray(row.checks)) &&
    Array.isArray(questions) && questions.every((q) => q?.id && q.text && typeof q.requiresHuman === "boolean") &&
    new Set(questions.map((q) => q.id)).size === questions.length &&
    Array.isArray(data.allowedActions) && Array.isArray(data.history) &&
    (!selected || data.attempt?.attemptId === selected) && (data.attempt === null || data.attempt?.attemptId);
}

export function createAcceptanceReport({ bridge, readWorkspace, workbenchTask, updateApprovals, openTab, refresh }) {
  let state;
  let revision = 0;
  // Keep unknown writes locked even across task switches. A newer revision/attempt
  // has a distinct key and can only be submitted after reading its own report.
  const locks = new Set();

  function scope(task) {
    const { actor, project, workspace } = readWorkspace();
    if (!task || workspace?.error || task.acceptanceMode !== "ACCEPTANCE_V1") return "";
    return JSON.stringify([project, actor, task.taskId]);
  }

  function reset() {
    state = null;
    revision++;
    for (const id of ["consoleAcceptanceSummary", "consoleAcceptanceReport"]) {
      const node = byId(id);
      if (!node) continue;
      node.hidden = true;
      node.replaceChildren();
    }
  }

  function active(entry) {
    return Boolean(entry && entry === state && entry.scope === scope(workbenchTask()));
  }

  function showReport() {
    openTab("evidence");
    byId("consoleAcceptanceReport")?.focus();
  }

  function render() {
    const task = workbenchTask();
    const entry = state;
    if (!active(entry)) {
      if (entry) reset();
      return;
    }
    const panel = byId("consoleAcceptanceReport");
    const summary = byId("consoleAcceptanceSummary");
    if (!panel || !summary) return;
    const { rev, phase } = task;
    const key = JSON.stringify([locale, revision, rev, phase]);
    if (entry.renderKey === key && panel.childElementCount) return;
    entry.renderKey = key;
    const { data, selected, error, path } = entry;
    summary.hidden = panel.hidden = false;
    summary.replaceChildren(reportLink(data, showReport));
    if (!data) {
      panel.replaceChildren(
        el("h3", { id: "consoleAcceptanceTitle", text: t("reportTitle") }),
        el("p", { attrs: { role: error ? "alert" : "status" }, text: error || t("loading") }),
        ...error ? [uiButton({ label: t("retry"), onClick: () => load({ select: selected }) })] : [],
        ...selected ? [uiButton({ label: t("reportCurrent"), onClick: () => load({ select: "" }) })] : []
      );
      return;
    }
    const historical = Boolean(selected || data.historical);
    const stale = data.taskRev !== revisionNumber(rev);
    const attempt = data.attempt;
    const actionKey = JSON.stringify([entry.scope, data.taskRev, attempt?.attemptId]);
    const locked = locks.has(actionKey);
    const reopen = data.canDecide && data.allowedActions.includes("REOPEN_FINAL") && data.reopen;
    const canRequest = !historical && !stale && !locked && attempt && attempt.state !== "ACTIVE" &&
      (reopen || data.allowedActions.includes("REVERIFY"));
    const current = () => load({ select: "" });
    panel.replaceChildren(...reportContent(data, {
      historical, current,
      select: (attemptId) => load({ select: attemptId }),
      history: entry.history,
      older: entry.cursor ? () => moreHistory(entry) : null,
      readEvidence: (id) => bridge.api(`${path}/evidence/${encodeURIComponent(id)}`),
      reopen, request: canRequest ? (reason) => requestAction(entry, actionKey, data, reason, reopen) : null,
      openApprovals: !historical && !stale && phase === "AWAITING_ACCEPTANCE" && data.canDecide
        ? () => openTab("approvals") : null,
      notice: entry.notice || (locked ? t("reportReconciling") : stale && !historical ? t("reportStale") : ""),
    }));
  }

  function changed() {
    revision++;
    render();
    updateApprovals();
  }

  async function load({ select, force = false } = {}) {
    const task = workbenchTask();
    const key = scope(task);
    if (!key) {
      if (state) reset();
      return;
    }
    if (state?.scope !== key) {
      state = {
        scope: key, path: `/v1/tasks/${encodeURIComponent(task.taskId)}/acceptance`,
        selected: "", seq: 0, answers: new Map(), history: [],
      };
    }
    const entry = state;
    if (select === undefined && (entry.selected || (entry.loading && !force))) return;
    const seq = ++entry.seq;
    entry.loading = true;
    if (select !== undefined || !entry.data && !entry.error) {
      entry.selected = select || "";
      entry.data = null;
      entry.signature = "";
      entry.error = entry.notice = "";
      entry.answers.clear();
      changed();
    }
    try {
      const query = entry.selected ? `?attemptId=${encodeURIComponent(entry.selected)}` : "";
      const data = await bridge.api(entry.path + query);
      if (!active(entry) || seq !== entry.seq) return;
      if (!validReport(data, entry.selected)) throw new Error(t("reportStale"));
      const signature = JSON.stringify(data);
      if (signature === entry.signature) return;
      if (entry.data?.attempt?.attemptId !== data.attempt?.attemptId) entry.notice = "";
      entry.data = withChecks(data);
      entry.signature = signature;
      entry.history = data.history;
      entry.cursor = data.nextCursor;
      entry.error = "";
    } catch (error) {
      if (!active(entry) || seq !== entry.seq) return;
      entry.data = null;
      entry.signature = "";
      entry.answers.clear();
      entry.error = safeErrorText(error);
    } finally {
      if (active(entry) && seq === entry.seq) entry.loading = false;
    }
    changed();
  }

  async function moreHistory(entry) {
    if (!active(entry) || entry.paging) return;
    const cursor = entry.cursor;
    entry.paging = true;
    try {
      const next = await bridge.api(`${entry.path}?cursor=${encodeURIComponent(cursor)}`);
      if (!active(entry) || entry.cursor !== cursor) return;
      entry.history = [...entry.history, ...next.history];
      entry.cursor = next.nextCursor;
    } catch (error) {
      entry.notice = safeErrorText(error);
    } finally {
      entry.paging = false;
    }
    if (active(entry)) changed();
  }

  async function requestAction(entry, key, data, reason, reopen) {
    if (!active(entry) || data !== entry.data || data.taskRev !== revisionNumber(workbenchTask().rev) || locks.has(key)) return;
    const { taskRev: expectedTaskRev, contractDigest, attempt: { attemptId } } = data;
    locks.add(key);
    entry.notice = t("reportReconciling");
    changed();
    try {
      const result = await bridge.api(`${entry.path}/actions`, {
        method: "POST", idempotencyKey: `ui-${reopen ? "reopen" : "reverify"}:${attemptId}:${expectedTaskRev}`,
        body: reopen ? {
          action: "REOPEN_FINAL", expectedTaskRev, contractDigest, reason,
          approvalId: reopen.approvalId, boundDigest: reopen.boundDigest,
          expectedApprovalRev: reopen.expectedApprovalRev,
        } : { action: "REVERIFY", attemptId, expectedTaskRev, contractDigest, reason },
      });
      if (reopen && result?.approvalId) entry.notice = t("reportReopened");
      else if (result?.actionId && result.commandId) entry.notice = t("reportQueued");
    } catch (error) {
      if (!uncertainWrite(error)) {
        locks.delete(key);
        entry.notice = safeErrorText(error);
      }
    }
    if (active(entry)) {
      await refresh();
      if (active(entry)) changed();
    }
  }

  function decision(task, approval) {
    if (!isContractTask(task, approval)) return null;
    const key = JSON.stringify([
      scope(task), task.rev, approval.approvalId, approval.approvalRev, approval.boundDigest,
    ]);
    const entry = state;
    if (!active(entry)) return { blocked: "loading" };
    const { data, selected, answers } = entry;
    const blocked = locks.has(key) ? "reportReconciling"
      : entry.error ? "reportStale" : !data ? "loading"
        : decisionBlock(task, approval, data, selected || data.historical);
    const extra = { expectedTaskRev: data?.taskRev, expectedApprovalRev: revisionNumber(approval.approvalRev) };
    const result = { key, blocked, data, extra, complete: true, questions: [], answers };
    if (blocked || approval.kind !== "FINAL") return result;
    if (entry.answerKey !== key) {
      entry.answerKey = key;
      answers.clear();
    }
    const { attemptId, reportDigest } = data.attempt;
    Object.assign(extra, { attemptId, contractDigest: data.contractDigest, reportDigest });
    result.questions = data.contract.reviewQuestions.filter((item) => item.requiresHuman);
    result.complete = result.questions.every((item) => answers.get(item.id) === true);
    const reviewAnswers = result.questions.filter((item) => answers.has(item.id))
      .map(({ id }) => ({ id, answer: answers.get(id) }));
    if (reviewAnswers.length) result.extra.reviewAnswers = reviewAnswers;
    return result;
  }

  function renderReview(box, plan, gov, inFlight) {
    if (!plan) return;
    box.append(reportLink(plan.data, showReport));
    if (!gov.canDecide) return;
    if (plan.blocked) {
      box.append(el("p", { attrs: { role: "status" }, text: t(plan.blocked) }));
      return;
    }
    if (!plan.questions.length) return;
    const group = el("div", { id: "consoleAcceptanceQuestions" }, [
      el("p", { text: t("reportReview") }),
    ]);
    plan.questions.forEach((question, index) => {
      const field = el("fieldset", { attrs: { disabled: inFlight } }, [
        el("legend", { text: question.text }),
      ]);
      for (const answer of [true, false]) {
        const input = el("input", {
          attrs: { type: "radio", name: `acceptance-review-${index}`, value: String(answer),
            checked: plan.answers.get(question.id) === answer },
          on: { change: () => {
            if (!input.checked || state?.answerKey !== plan.key) return;
            plan.answers.set(question.id, answer);
            const button = box.querySelector('[data-choice="ACCEPT"]');
            if (button) button.disabled = !plan.questions.every((item) => plan.answers.get(item.id) === true);
          } },
        });
        field.append(el("label", {}, [input, t(answer ? "reportYes" : "reportNo")]));
      }
      group.append(field);
    });
    box.append(group);
  }

  function lockDecision(plan) {
    locks.add(plan.key);
    revision++;
  }

  function unlockDecision(plan) {
    locks.delete(plan.key);
    revision++;
  }

  return { load, reset, render, decision, renderReview, lockDecision, unlockDecision, version: () => revision };
}
