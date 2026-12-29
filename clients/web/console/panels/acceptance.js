// Display the coordinator's verdict and the original observations without interpreting evidence as markup.
import { el } from "../core/dom.js";
import { formatTime } from "../core/format.js";
import { uiButton } from "../core/ui.js";
import { t } from "../shell/language.js";
import { safeErrorText } from "../shell/dom.js";

function text(value) {
  if (value == null) return "";
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function record(label, value) {
  if (value == null || value === "") return null;
  return el("div", { className: "ac-report-value" }, [
    el("strong", { text: label }), el("pre", { text: text(value) }),
  ]);
}

function details(label, children, open = false) {
  return el("details", { attrs: { open } }, [el("summary", { text: label }), ...children]);
}

const reasons = {
  BROWSER_UNAVAILABLE: "reportBrowser", TIMEOUT: "reportTimeout", VERIFICATION_TIMEOUT: "reportTimeout",
  MISSING_EVIDENCE: "reportEvidenceMissing", EVIDENCE_MISSING: "reportEvidenceMissing",
  MISSING_CHECK: "reportNoResult", BASELINE_NOT_ESTABLISHED: "reportBaselineMissing",
  NOT_REPRODUCED: "reportBaselineMissing", BASELINE_NOT_REPRODUCED: "reportBaselineMissing",
  RESULT_CONFLICT: "reportConflict", SELF_CHECK_FAILED: "reportSelfCheck",
  MISMATCH: "reportMismatch", RESULT_MISMATCH: "reportMismatch", REGRESSION: "reportRegression",
};

function reasonList(codes) {
  const entries = [...new Set(codes.filter((code) => code && code !== "MATCH"))];
  if (!entries.length) return null;
  return el("ul", { className: "ac-report-reasons" }, entries.map((code) => el("li", {
    text: Object.hasOwn(reasons, code) ? `${t(reasons[code])} · ${code}` : text(code),
  })));
}

function verdict(status) {
  if (status === "PASS") return t("evidenceAssertionPass");
  if (status === "FAIL") return t("evidenceAssertionFail");
  return t("evidenceAssertionUnknown");
}

function round(attempt) {
  if (!attempt) return t("reportPending");
  const status = attempt.state === "ACTIVE" ? t("reportActive")
    : attempt.state === "VOID" ? t("reportVoid") : verdict(attempt.outcome);
  return `${t("reportRound", { number: attempt.attemptNo })} · ${status}`;
}

function evidencePreview(id, readEvidence) {
  const box = el("div", { attrs: { role: "status" } });
  const preview = details(t("reportPreview", { id }), [box]);
  preview.addEventListener("toggle", async () => {
    if (!preview.open || box.childElementCount) return;
    box.append(el("p", { text: t("loading") }));
    try {
      const item = await readEvidence(id);
      box.replaceChildren(el("p", { text: [item.kind, item.availability, text(item.redaction)].filter(Boolean).join(" · ") }));
      if (item.digest) box.append(record(t("evidenceDigest"), item.digest));
      if (item.availability === "LOCAL_ONLY") box.append(el("p", { text: t("reportLocal") }));
      box.append(el("pre", { text: text(item.preview) || t("reportUnavailable") }));
    } catch (error) {
      box.replaceChildren(el("p", {
        text: error.status === 410 ? t("reportExpired") : safeErrorText(error),
      }));
    }
  });
  return preview;
}

function checkRow(check, spec, readEvidence) {
  const status = check.status || "UNKNOWN";
  const label = [verdict(status), check.checkId, check.instanceId].filter(Boolean).join(" · ");
  const source = { VERIFIER_CHECKED: "reportVerifier", COORDINATOR_RECOMPUTED: "reportRecomputed" }[check.comparisonSource];
  return details(label, [
    reasonList([check.reasonCode, ...(check.reasonCodes || []), check.regression && "REGRESSION"]),
    source && el("p", { className: "ac-wb-hint", text: t(source) }),
    el("div", { className: "ac-report-observations" }, [
      record(t("evidenceExpected"), spec?.expected),
      record(t("reportBaseline"), check.baselineObservation),
      record(t("evidenceActual"), check.observation ?? t("reportNoResult")),
    ]),
    record(t("reportReported"), check.reportedObservations),
    details(t("reportInputs"), [
      record(t("acceptanceMethod"), {
        probeRef: spec?.probeRef, comparatorRef: spec?.comparatorRef, inputs: spec?.inputs,
        expectedSourceRef: spec?.expectedSourceRef, requiredEvidence: spec?.requiredEvidence,
        inputsDigest: check.inputsDigest, comparisonSource: check.comparisonSource,
      }),
    ]),
    ...(check.evidenceIds || []).map((id) => evidencePreview(id, readEvidence)),
  ], status !== "PASS");
}

function criterionRow(item, contract, readEvidence) {
  const spec = contract.criteria.find((row) => row.id === item.criterionId);
  const kind = t(item.required ? "reportRequired" : "reportAdvisory");
  const checks = item.checks || [];
  return el("article", { attrs: { "data-criterion": item.criterionId, "data-result": item.status } }, [
    el("h4", { text: `${kind} · ${verdict(item.status)} · ${spec?.description || item.criterionId}` }),
    el("p", { className: "ac-wb-hint", text: [item.criterionId, item.objective, spec?.sourceRef].filter(Boolean).join(" · ") }),
    reasonList(item.reasonCodes || []),
    ...checks.map((check) => checkRow(check, spec?.checks.find((s) => s.id === check.checkId), readEvidence)),
    !checks.length && el("p", { text: t("reportNoResult") }),
  ]);
}

function summaryLine(data) {
  const required = data.criteria.filter((row) => row.required);
  const pass = required.filter((row) => row.status === "PASS").length;
  const advisory = data.criteria.filter((row) => !row.required && row.status !== "PASS").length;
  return [data.historical && t("reportHistorical"), round(data.attempt),
    data.attempt?.state === "CLOSED" && t("reportCounts", { pass, total: required.length, advisory })]
    .filter(Boolean).join(" · ");
}

export function reportLink(data, onClick) {
  return el("div", { className: "ac-report-link" }, [
    el("strong", { text: data ? summaryLine(data) : t("reportTitle") }),
    uiButton({ label: t("reportOpen"), onClick }),
  ]);
}

const advice = {
  ENVIRONMENT: "reportRecover", MISSING_OBSERVATION: "reportSupplement",
  CONFLICT: "reportResolve", BLOCKED: "reportResolve", PRODUCT: "reportRepair",
};

function diagnosis(data) {
  const result = data.attempt?.diagnosis;
  const hint = data.reverificationBlocked === "BUDGET_EXHAUSTED"
    ? "reportNoBudget" : advice[result?.category];
  if (!result && !hint) return null;
  return el("div", { className: "ac-report-advice" }, [
    hint && el("p", { text: t(hint) }),
    result && details(t("reportDiagnosis"), [record(t("reportDiagnosis"), result)]),
  ]);
}

function actionForm(request, reopen) {
  const reason = el("textarea", {
    id: "consoleReverifyReason", attrs: { rows: "2", maxlength: "2000", required: true },
  });
  const button = uiButton({
    id: "consoleReverify", label: t(reopen ? "reportReopen" : "reportReverify"), variant: "primary",
    onClick: () => {
      if (reason.value.trim()) request(reason.value.trim());
      else reason.focus();
    },
  });
  return el("div", { className: "ac-report-action" }, [
    el("label", { attrs: { for: reason.id }, text: t(reopen ? "reportReopenReason" : "reportReason") }), reason, button,
  ]);
}

export function reportContent(data, options) {
  const { attempt, contract, criteria } = data;
  const { historical, history, current, select, older, readEvidence, request, openApprovals } = options;
  const output = [
    el("h3", { id: "consoleAcceptanceTitle", text: t("reportTitle") }),
    historical && !data.historical && el("strong", { text: t("reportHistorical") }),
    historical && uiButton({ label: t("reportCurrent"), onClick: current }),
    el("p", { className: "ac-report-headline", text: summaryLine(data) }),
  ];
  if (attempt?.state === "ACTIVE") {
    const checks = criteria.flatMap((item) => item.checks || []);
    const done = checks.filter((item) => ["PASS", "FAIL"].includes(item.status)).length;
    const total = contract.criteria.reduce((n, item) => n + item.checks.length, 0);
    output.push(el("p", { text: t("reportProgress", { done, total: Math.max(total, checks.length) }) }));
    if (attempt.deadline) output.push(el("p", { text: t("reportDeadline", { time: formatTime(attempt.deadline) }) }));
  }
  if (attempt?.state === "CLOSED") {
    output.push(el("strong", { text: t(attempt.eligible ? "evidenceEligible" : "evidenceNotEligible") }));
  }
  if (attempt?.blockers?.length) {
    output.push(el("h4", { text: t("reportBlocked") }), reasonList(attempt.blockers));
  }
  if (!historical && (attempt?.diagnosis || data.reverificationBlocked)) output.push(diagnosis(data));
  if (attempt?.depthReview) output.push(details(t("reportDepthReview"), [record(t("reportDepthReview"), attempt.depthReview)]));
  if (request) output.push(actionForm(request, options.reopen));
  if (openApprovals) output.push(uiButton({ label: t("reportApprovals"), onClick: openApprovals }));
  if (options.notice) output.push(el("p", { attrs: { role: "status" }, text: options.notice }));
  if (attempt) output.push(...criteria.map((item) => criterionRow(item, contract, readEvidence)));
  if (contract.reviewQuestions.length) {
    output.push(el("h4", { text: t("acceptanceQuestions") }), el("ul", {}, contract.reviewQuestions.map(
      (item) => el("li", { text: `${t(item.requiresHuman ? "reportRequired" : "reportAdvisory")} · ${item.text}` })
    )));
  }
  if (data.remainingBudget?.toolCalls != null) {
    const { toolCalls, durationMs, reworks, reverifies } = data.remainingBudget;
    output.push(el("p", { text: t("reportBalance", {
      calls: toolCalls, seconds: Math.floor(durationMs / 1000), writes: reworks, reads: reverifies,
    }) }));
  }
  output.push(details(t("reportBudget"), [record(t("reportBudget"), data.remainingBudget)]));
  output.push(details(t("reportTrace"), [
    record(t("acceptanceSequence"), attempt?.methodTrace), record(t("reportHistory"), data.methodHistory),
    record(t("reportControls"), attempt?.controlDetails),
  ]));
  output.push(details(t("reportBindings"), [
    record(t("evidenceDigest"), {
      taskRev: data.taskRev, goalVersion: data.goalVersion, contractDigest: data.contractDigest, runId: attempt?.runId,
      attemptId: attempt?.attemptId, candidateDigest: attempt?.candidateDigest,
      verificationPlanDigest: attempt?.verificationPlanDigest, reportDigest: attempt?.reportDigest,
    }),
  ]));
  if (history.length || older) {
    output.push(el("h4", { text: t("reportHistory") }));
    output.push(el("div", { className: "ac-report-history" }, [
      ...history.map((item) => uiButton({
        label: round(item), disabled: item.attemptId === attempt?.attemptId,
        attrs: { "data-attempt-id": item.attemptId }, onClick: () => select(item.attemptId),
      })),
      older && uiButton({ label: t("reportOlder"), onClick: older }),
    ]));
  }
  return output.filter(Boolean);
}
