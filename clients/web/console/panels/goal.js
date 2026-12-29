import {
  textValue, goalDerivedFor, goalDraftStale, derivedCompileStale, goalReasonDefault,
} from "../actions/goal-draft.js";
import { el, byId } from "../core/dom.js";
import { issueOriginOf } from "../core/format.js";
import {
  GOAL_INSTRUCTION_MAX, clauseLabel, sourceRefLabel, goalDraftSignature,
  goalRevisionEligibility, goalSummary,
} from "../core/stage3b.js";
import { uiButton, uiField } from "../core/ui.js";
import { singleLine as wbSingleLine } from "../core/workbench.js";
import { wbBadge, wbPhaseText, stage3bNoticeBox, stage3bNoticeText, stage3bErrorBox } from "./common.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { replaceChildrenClean, appendClean } from "../shell/dom.js";
import { t, locale } from "../shell/language.js";

function goalPreflightLabel(entry) {
  const params = entry.details || entry || {};
  const map = {
    GOAL_MISSING: "wbGoalErrClausesRequired",
    REASON_REQUIRED: "wbGoalErrReasonRequired",
    REASON_CONTROL_CHARS: "wbGoalErrReasonControl",
    INSTRUCTION_REQUIRED: "wbGoalErrInstructionRequired",
    INSTRUCTION_TOO_LONG: "wbGoalErrInstructionLong",
    INSTRUCTION_CONTROL_CHARS: "wbGoalErrControlChars",
    TOO_MANY_CLAUSES: "wbGoalErrTooMany",
    CLAUSES_REQUIRED: "wbGoalErrClausesRequired",
    DUPLICATE_CLAUSE_ID: "wbGoalErrDuplicateClause",
    CLAUSE_OBJECT_REF_REQUIRED: "wbGoalErrClauseObject",
    CLAUSE_ACTION_REQUIRED: "wbGoalErrClauseAction",
    CLAUSE_SUBJECT_REQUIRED: "wbGoalErrClauseSubject",
    CLAUSE_CONDITIONS_INVALID: "wbGoalErrClauseConditions",
    CLAUSE_EXCEPTIONS_INVALID: "wbGoalErrClauseConditions",
    ALLOW_DENY_CONFLICT: "wbGoalErrConflict",
    ACCEPTANCE_REFS_REQUIRED: "wbGoalErrAcceptance",
    TOO_MANY_ACCEPTANCE_REFS: "wbGoalErrTooMany",
    ACCEPTANCE_REF_EMPTY: "wbGoalErrAcceptance",
    ACCEPTANCE_REF_CONTROL_CHARS: "wbGoalErrControlChars",
    SOURCE_REFS_REQUIRED: "wbGoalErrSources",
    TOO_MANY_SOURCE_REFS: "wbGoalErrTooMany",
    SOURCE_REF_EMPTY: "wbGoalErrSourceEmpty",
    GOAL_BASE_STALE: "wbGoalErrBaseStale",
    CLAUSE_POLARITY_MISMATCH: "wbGoalWarnPolarity",
    SERVER_RECOMPUTES: "wbGoalWarnServer",
  };
  const key = map[entry.code] || "wbGoalErrorGeneric";
  const paramsOut = { ...params };
  if (key === "wbGoalErrInstructionLong" || key === "wbGoalErrTooMany") paramsOut.max = params.max || (key === "wbGoalErrInstructionLong" ? GOAL_INSTRUCTION_MAX : 32);
  if (key === "wbGoalErrClauseObject" || key === "wbGoalErrClauseAction" || key === "wbGoalErrClauseSubject" || key === "wbGoalErrClauseConditions" || key === "wbGoalErrDuplicateClause" || key === "wbGoalErrConflict" || key === "wbGoalErrSourceEmpty" || key === "wbGoalErrBaseStale" || key === "wbGoalWarnPolarity") {
    paramsOut.label = params.label || `${params.side || ""}[${params.index ?? ""}]`;
    paramsOut.objectRef = params.objectRef || params.key || "—";
    paramsOut.baseline = params.baseline || "—";
    paramsOut.current = params.current || "—";
  }
  return t(key, paramsOut);
}

function goalClauseRowNode(side, clause, index, readOnly) {
  const row = el("li", {
    className: "ac-wb-goal-clause",
    attrs: {
      "data-goal-clause": "true",
      "data-side": side,
      "data-index": String(index),
      "data-clause-id": textValue(clause.clauseId),
    },
  });
  row.append(
    el("div", { className: "ac-wb-row-head" }, [
      el("strong", { text: `${t("wbGoalClauseRow", { index: index + 1 })} · ${clauseLabel(clause)}` }),
      readOnly
        ? null
        : uiButton({
            label: t("wbGoalRemoveClause"),
            variant: "ghost",
            size: "sm",
            attrs: {
              "data-wb-action": "goal-remove-clause",
              "data-side": side,
              "data-index": String(index),
              "data-focus-key": `goal-remove:${side}:${index}`,
              "aria-label": `${t("wbGoalRemoveClause")} ${side} #${index + 1}`,
            },
          }),
    ].filter(Boolean))
  );
  if (readOnly) {
    row.append(el("p", { className: "ac-wb-hint", text: clauseLabel(clause) }));
    return row;
  }
  const field = (name, labelKey, value, opts = {}) =>
    el("label", { className: "ac-field" }, [
      el("span", { className: "ac-field-label", text: t(labelKey) }),
      el(opts.multiline ? "textarea" : "input", {
        className: opts.multiline ? "ac-wb-textarea ac-wb-mono" : "ac-wb-input",
        attrs: {
          "data-goal-field": name,
          "data-focus-key": `goal-clause:${side}:${index}:${name}`,
          "aria-label": `${t(labelKey)} ${side} #${index + 1}`,
          ...(opts.multiline ? { rows: "2" } : {}),
          ...(opts.placeholder ? { placeholder: opts.placeholder } : {}),
        },
        value: value === undefined || value === null ? "" : String(value),
      }),
    ]);
  const conditions = Array.isArray(clause.conditions) ? clause.conditions.join("\n") : "";
  const grid = el("div", { className: "ac-wb-goal-clause-grid" }, [
    field("objectRef", "wbGoalClauseObject", clause.objectRef || "", { placeholder: "path:..." }),
    field("action", "wbGoalClauseAction", clause.action || ""),
    field("subject", "wbGoalClauseSubject", clause.subject || ""),
    field("phase", "wbGoalClausePhase", clause.phase || ""),
    field("verification", "wbGoalClauseVerification", clause.verification || ""),
  ]);
  row.append(grid, field("conditions", "wbGoalClauseConditions", conditions, { multiline: true }));
  return row;
}

function goalDiffContentNode(task, draft) {
  const derived = goalDerivedFor(task, draft);
  const diff = derived.diff;
  const wrap = el("div", { className: "ac-wb-goal-diff-body" });
  wrap.append(
    el("p", {
      className: "ac-wb-hint",
      id: "consoleGoalChangesCount",
      attrs: { "data-wb-goal-changes": String(diff.total) },
      text: t("wbGoalChangesCount", { count: diff.total }),
    })
  );
  if (diff.unchanged) {
    wrap.append(el("p", { className: "ac-wb-empty", id: "consoleGoalDiffEmpty", text: t("wbGoalDiffEmpty") }));
  }
  const section = (key, titleKey, node) => {
    const box = el("div", { className: "ac-wb-diff-section", attrs: { "data-goal-diff": key } });
    box.append(el("h4", { text: t(titleKey) }), node);
    return box;
  };
  if (diff.instructionChanged) {
    const node = el("div", {
      className: "ac-wb-diff-item",
      attrs: { "data-goal-diff-item": "true", "data-side": "instruction", "data-change": "changed" },
    }, [
      el("span", { className: "ac-wb-diff-old", text: diff.instructionBefore || "—" }),
      el("span", { className: "ac-wb-diff-new", text: diff.instructionAfter || "—" }),
    ]);
    wrap.append(section("instruction", "wbGoalDiffInstruction", node));
  }
  for (const [side, titleKey] of [["allow", "wbGoalDiffAllow"], ["deny", "wbGoalDiffDeny"]]) {
    const sd = diff[side];
    if (!sd.count) continue;
    const list = el("ul", { className: "ac-wb-list" });
    for (const clause of sd.added) list.append(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": side, "data-change": "added" }, text: `+ ${clauseLabel(clause)}` }));
    for (const clause of sd.removed) list.append(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": side, "data-change": "removed" }, text: `− ${clauseLabel(clause)}` }));
    for (const change of sd.changed) list.append(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": side, "data-change": "changed" }, text: `~ ${clauseLabel(change.clause)} · ${t("wbGoalDiffChangedFields", { fields: change.fields.join(", ") })}` }));
    wrap.append(section(side, titleKey, list));
  }
  for (const [key, titleKey] of [["acceptanceRefs", "wbGoalDiffAcceptance"], ["sourceRefs", "wbGoalDiffSources"]]) {
    const rd = diff[key];
    if (!rd.count) continue;
    const list = el("ul", { className: "ac-wb-list" });
    for (const item of rd.added) list.append(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": key, "data-change": "added" }, text: `+ ${key === "sourceRefs" ? sourceRefLabel(item) : item}` }));
    for (const item of rd.removed) list.append(el("li", { attrs: { "data-goal-diff-item": "true", "data-side": key, "data-change": "removed" }, text: `− ${key === "sourceRefs" ? sourceRefLabel(item) : item}` }));
    wrap.append(section(key, titleKey, list));
  }
  if (diff.extrasChanged || diff.sopChanged) {
    wrap.append(section("extras", "wbGoalDiffExtras", el("p", { className: "ac-wb-hint", text: t("wbGoalDiffExtrasChanged") })));
  }
  return wrap;
}

function goalPreflightContentNode(task, draft) {
  const derived = goalDerivedFor(task, draft);
  const wrap = el("div", { className: "ac-wb-preflight-body" });
  if (!derived.validation.errors.length && !derived.validation.warnings.length) {
    wrap.append(el("p", { className: "ac-wb-hint", id: "consoleGoalPreflightOk", text: t("wbGoalPreflightOk") }));
  }
  for (const entry of derived.validation.errors) {
    wrap.append(el("p", { className: "ac-wb-preflight-error", attrs: { "data-goal-preflight": "error", "data-code": entry.code, role: "alert" }, text: goalPreflightLabel(entry) }));
  }
  for (const entry of derived.validation.warnings) {
    wrap.append(el("p", { className: "ac-wb-hint", attrs: { "data-goal-preflight": "warning", "data-code": entry.code }, text: goalPreflightLabel(entry) }));
  }
  return wrap;
}

export { goalPreflightLabel };

export function createGoalPanel({
  getDraftState, goalDraftFor, stage3bTaskState, readWorkspace, scenarioLabelFor,
  rememberTaskPanel, getWorkbench,
}) {
  function refreshGoalDerivedDom(task) {
    const sb = getDraftState();
    if (!sb || !task) return;
    const draft = goalDraftFor(task);
    const diffNode = byId("consoleGoalDiff");
    if (diffNode) diffNode.replaceChildren(goalDiffContentNode(task, draft));
    const preflightNode = byId("consoleGoalPreflight");
    if (preflightNode) preflightNode.replaceChildren(goalPreflightContentNode(task, draft));
    const staleNode = byId("consoleGoalStale");
    if (staleNode) {
      const stale = goalDraftStale(task, draft);
      staleNode.hidden = !stale;
      staleNode.textContent = stale
        ? t("wbGoalStale", { baseline: draft.baseline.goalVersion, current: String(task.goalVersion || "") })
        : "";
    }
    const jsonNode = byId("consoleGoalJson");
    if (jsonNode && !draft.jsonDirty) jsonNode.value = JSON.stringify(draft.goal, null, 2);
    const instrCount = byId("consoleGoalInstructionCount");
    if (instrCount) instrCount.textContent = `${String(draft.goal.instructionRef || "").length} / ${GOAL_INSTRUCTION_MAX}`;
    const reqCount = byId("consoleGoalRequirementCount");
    if (reqCount) reqCount.textContent = `${String(draft.requirement || "").length} / 8000`;
    const candidateStale = byId("consoleGoalCandidateStale");
    if (candidateStale && draft.compileResult) {
      const stale = derivedCompileStale(task, draft);
      candidateStale.hidden = !stale;
      candidateStale.dataset.stale = stale ? "true" : "false";
    }
    const candidateBox = byId("consoleGoalCandidate");
    if (candidateBox && draft.compileResult) {
      candidateBox.dataset.wbCompiledStale = derivedCompileStale(task, draft) ? "true" : "false";
    }
    const appliedNode = byId("consoleGoalCandidateApplied");
    if (appliedNode && !draft.candidateApplied) appliedNode.remove();
    const applyCandidate = byId("consoleGoalApplyCandidate");
    if (applyCandidate && draft.compileResult) {
      const applyDisabled = derivedCompileStale(task, draft);
      applyCandidate.disabled = applyDisabled;
      applyCandidate.setAttribute("aria-disabled", applyDisabled ? "true" : "false");
    }
    const submit = byId("consoleGoalSubmit");
    if (submit) {
      const derived = goalDerivedFor(task, draft);
      const per = stage3bTaskState(task).goal;
      const submitDisabled = Boolean(per.inFlight || !derived.validation.ok || derived.stale);
      submit.disabled = submitDisabled;
      submit.setAttribute("aria-disabled", submitDisabled ? "true" : "false");
    }
  }

  function goalRenderSignature(task) {
    const state = readWorkspace();
    if (!getDraftState()) return "";
    const draft = goalDraftFor(task);
    const per = stage3bTaskState(task).goal;
    const derived = goalDerivedFor(task, draft);
    return JSON.stringify({
      locale: locale,
      actor: state.actor,
      taskId: task.taskId,
      rev: task.rev,
      goalVersion: task.goalVersion,
      phase: task.phase,
      approvals: (task.approvals || []).map((a) => [a.approvalId, a.kind, a.state, a.choice]),
      scenario: task.scenarioPack || null,
      issue: task.issueOrigin || null,
      draft: {
        goal: goalDraftSignature(draft.goal),
        reason: draft.reason,
        requirement: draft.requirement,
        jsonOpen: draft.jsonOpen,
        clausesOpen: Boolean(draft.clausesOpen),
        candidateApplied: draft.candidateApplied,
        compile: draft.compileResult
          ? [draft.compileRequirement, draft.compileDraftSig, derived.compile ? derived.compile.stale : null]
          : null,
      },
      derived: [derived.validation.ok, derived.validation.errors.map((e) => e.code), derived.validation.warnings.map((e) => e.code), derived.stale],
      state: [per.inFlight, per.error, per.notice, per.compileInFlight, per.compileError],
    });
  }

  function renderWorkbenchGoal(task) {
    const container = byId("consoleGoalRevision");
    if (!container) return;
    const signature = goalRenderSignature(task);
    if (container.childElementCount && getDraftState().sectionKeys.goal === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const per = stage3bTaskState(task).goal;
    const draft = goalDraftFor(task);
    const derived = goalDerivedFor(task, draft);
    const elig = goalRevisionEligibility(task);
    const summary = goalSummary(task);
    const { hintKey, hintParams } = goalReasonDefault(task);
    const scenario = scenarioLabelFor(task) || "—";
    const issue = issueOriginOf(task.issueOrigin);
    const body = [];
    container.dataset.available = elig.available ? "true" : "false";
    container.dataset.phase = String(task.phase || "");
    body.push(
      el("div", { className: "ac-wb-head" }, [
        el("h2", { className: "ac-wb-title", id: "consoleGoalRevisionTitle", text: t("wbGoalTitle") }),
        wbBadge(`${t("wbGoalVersion")} v${summary.goalVersion}`, "idle"),
      ])
    );

    if (!elig.available) {
      // Stage 6B: unavailable goal revision renders a one-line reason and a
      // read-only summary only. No editor, inputs, or action buttons are created.
      body.push(
        el("p", {
          className: "ac-wb-empty ac-state-unavailable",
          id: "consoleGoalRevisionUnavailable",
          attrs: { "data-goal-phase": String(task.phase || ""), "data-goal-reason": "phase", "data-state": "unavailable" },
          text: t("goalUnavailablePhase", { phase: wbPhaseText(task.phase) }),
        })
      );
      body.push(goalCurrentSummaryNode(task, summary, scenario, issue));
      body.push(el("p", { className: "ac-wb-status", id: "consoleGoalStatus", attrs: { role: "status", "aria-live": "polite", tabindex: "-1" }, text: "" }));
      body.push(stage3bNoticeBox("consoleGoalNotice", stage3bNoticeText(per.notice)));
      body.push(stage3bErrorBox("consoleGoalError", "wbGoalErrorTitle", per.error));
      container.hidden = false;
      replaceChildrenClean(container, ...body);
      rememberTaskPanel("goal", signature);
      restorePanelsSnapshot(container, snapshot);
      return;
    }

    body.push(el("p", { className: "ac-wb-hint", id: "consoleGoalNote", text: t("wbGoalNote") }));
    body.push(goalCurrentSummaryNode(task, summary, scenario, issue));
    body.push(el("p", { className: "ac-wb-hint", id: "consoleGoalContext", text: t(hintKey, hintParams) }));
    body.push(el("div", {
      className: "ac-wb-alert ac-notice",
      id: "consoleGoalStale",
      attrs: { role: "alert", "data-stale": derived.stale ? "true" : "false", "data-tone": "warning" },
      hidden: !derived.stale,
      text: derived.stale ? t("wbGoalStale", { baseline: draft.baseline.goalVersion, current: String(task.goalVersion || "") }) : "",
    }));

    // NL-first composer: describe -> compile -> candidate -> apply to draft -> diff.
    const editor = el("div", { className: "ac-wb-goal-editor ac-goal-composer", id: "consoleGoalEditor" });
    editor.append(
      el("h3", { className: "ac-wb-subtitle", id: "consoleGoalComposerTitle", text: t("goalComposerTitle") }),
      el("p", { className: "ac-wb-hint", id: "consoleGoalComposerHint", text: t("goalComposerHint") })
    );
    const instructionControl = el("textarea", {
      className: "ac-wb-textarea",
      id: "consoleGoalInstruction",
      attrs: { rows: "3", maxlength: String(GOAL_INSTRUCTION_MAX), "data-focus-key": "goal-instruction" },
      value: draft.goal.instructionRef || "",
    });
    editor.append(
      uiField({
        id: "consoleGoalInstruction",
        ids: {
          control: "consoleGoalInstruction",
          label: "consoleGoalInstructionLabel",
          hint: "consoleGoalInstructionHint",
          error: "consoleGoalInstructionError",
          counter: "consoleGoalInstructionCount",
        },
        label: t("wbGoalInstruction"),
        hint: t("wbGoalInstructionHint", { max: GOAL_INSTRUCTION_MAX }),
        counter: `${String(draft.goal.instructionRef || "").length} / ${GOAL_INSTRUCTION_MAX}`,
        control: instructionControl,
      })
    );
    const requirementControl = el("textarea", {
      className: "ac-wb-textarea",
      id: "consoleGoalRequirement",
      attrs: { rows: "3", maxlength: "8000", "data-focus-key": "goal-requirement", placeholder: t("wbGoalRequirementPlaceholder") },
      value: draft.requirement || "",
    });
    editor.append(
      uiField({
        id: "consoleGoalRequirement",
        ids: {
          control: "consoleGoalRequirement",
          label: "consoleGoalRequirementLabel",
          hint: "consoleGoalRequirementHint",
          error: "consoleGoalRequirementError",
          counter: "consoleGoalRequirementCount",
        },
        label: t("wbGoalRequirementLabel"),
        hint: t("wbGoalCompilerHint"),
        counter: `${String(draft.requirement || "").length} / 8000`,
        control: requirementControl,
      })
    );
    editor.append(
      el("div", { className: "ac-wb-actions" }, [
        uiButton({
          id: "consoleGoalCompileButton",
          label: per.compileInFlight ? t("wbGoalCompiling") : t("wbGoalCompileButton"),
          variant: "secondary",
          size: "md",
          disabled: Boolean(per.compileInFlight),
          attrs: {
            "data-wb-action": "goal-compile",
            "data-focus-key": "goal-compile",
            "aria-busy": per.compileInFlight ? "true" : undefined,
          },
        }),
      ]),
      el("p", { className: "ac-wb-status", id: "consoleGoalCompileStatus", attrs: { role: "status", "aria-live": "polite" }, text: per.compileInFlight ? t("wbGoalCompiling") : "" })
    );
    const compileErrorNode = stage3bErrorBox("consoleGoalCompileError", "wbGoalErrorTitle", per.compileError);
    if (compileErrorNode) editor.append(compileErrorNode);
    if (!draft.compileResult) {
      editor.append(el("p", { className: "ac-wb-hint", id: "consoleGoalCandidateEmpty", text: t("wbGoalCandidateEmpty") }));
    } else {
      const cand = draft.compileResult;
      const goalCand = cand.goal || {};
      const candBox = el("div", { className: "ac-wb-goal-candidate", id: "consoleGoalCandidate", attrs: { "data-wb-compiled-stale": derived.compile && derived.compile.stale ? "true" : "false" } });
      candBox.append(
        el("h4", { text: t("wbGoalCandidateTitle") }),
        el("p", { className: "ac-wb-hint", text: t("wbGoalCandidateInstruction") }),
        el("p", { attrs: { "data-wb-candidate": "instruction" }, text: goalCand.instructionRef || "—" })
      );
      const candList = (side) => {
        const list = el("ul", { className: "ac-wb-list", id: side === "allow" ? "consoleGoalCandidateAllow" : "consoleGoalCandidateDeny" });
        for (const clause of Array.isArray(goalCand[side]) ? goalCand[side] : []) {
          list.append(el("li", { attrs: { "data-wb-candidate-item": side }, text: clauseLabel(clause) }));
        }
        if (!list.childElementCount) list.append(el("li", { className: "ac-wb-empty", text: "—" }));
        return list;
      };
      candBox.append(
        el("p", { className: "ac-wb-hint", text: `${t("wbGoalCandidateAllow")} (${(goalCand.allow || []).length})` }), candList("allow"),
        el("p", { className: "ac-wb-hint", text: `${t("wbGoalCandidateDeny")} (${(goalCand.deny || []).length})` }), candList("deny"),
        el("p", { className: "ac-wb-hint", attrs: { "data-wb-candidate": "acceptance" }, text: (goalCand.acceptanceRefs || []).join(", ") || "—" }),
        el("p", { className: "ac-wb-hint", attrs: { "data-wb-candidate": "sources" }, text: (goalCand.sourceRefs || []).map(sourceRefLabel).join(", ") || "—" })
      );
      const qBox = el("div", { attrs: { "data-wb-candidate": "questions" } });
      qBox.append(el("h4", { text: t("wbGoalCandidateQuestions") }));
      const qList = el("ul", { className: "ac-wb-list", id: "consoleGoalCandidateQuestions" });
      for (const q of cand.questions || []) qList.append(el("li", { text: `${q.question}${q.reason ? ` — ${q.reason}` : ""}` }));
      if (!qList.childElementCount) qList.append(el("li", { className: "ac-wb-empty", text: "—" }));
      qBox.append(qList);
      const wBox = el("div", { attrs: { "data-wb-candidate": "warnings" } });
      wBox.append(el("h4", { text: t("wbGoalCandidateWarnings") }));
      const wList = el("ul", { className: "ac-wb-list", id: "consoleGoalCandidateWarnings" });
      for (const w of cand.warnings || []) wList.append(el("li", { text: w }));
      if (!wList.childElementCount) wList.append(el("li", { className: "ac-wb-empty", text: "—" }));
      wBox.append(wList);
      candBox.append(qBox, wBox);
      candBox.append(
        el("p", { className: "ac-wb-hint", id: "consoleGoalCandidateStale", hidden: !(derived.compile && derived.compile.stale), attrs: { "data-stale": derived.compile && derived.compile.stale ? "true" : "false" }, text: t("wbGoalCandidateStale") }),
        el("div", { className: "ac-wb-actions" }, [
          uiButton({
            id: "consoleGoalApplyCandidate",
            label: t("wbGoalApplyCandidate"),
            variant: "secondary",
            size: "md",
            disabled: Boolean(derived.compile && derived.compile.stale),
            attrs: { "data-wb-action": "goal-apply-candidate", "data-focus-key": "goal-apply-candidate" },
          }),
        ])
      );
      editor.append(candBox);
    }
    if (draft.candidateApplied) {
      editor.append(el("p", { className: "ac-wb-hint", id: "consoleGoalCandidateApplied", attrs: { role: "status" }, text: t("wbGoalCandidateApplied") }));
    }
    body.push(editor);

    // Reason (kept as the review-note target; echoed in the confirm dialog).
    const reasonBlock = el("div", { className: "ac-wb-goal-reason", id: "consoleGoalReasonBlock" });
    const reasonControl = el("input", {
      className: "ac-wb-input",
      id: "consoleGoalReason",
      attrs: { type: "text", maxlength: "512", autocomplete: "off", "data-focus-key": "goal-reason", placeholder: t("wbGoalReasonPlaceholder") },
      value: draft.reason || "",
    });
    reasonBlock.append(
      uiField({
        id: "consoleGoalReason",
        ids: {
          control: "consoleGoalReason",
          label: "consoleGoalReasonLabel",
          hint: "consoleGoalReasonHint",
          error: "consoleGoalReasonError",
          counter: "",
        },
        label: t("wbGoalReasonLabel"),
        required: true,
        hint: t("wbGoalReasonHint"),
        control: reasonControl,
      }),
      el("p", { className: "ac-wb-hint", id: "consoleGoalReasonEchoHint", text: t("goalReasonEcho") })
    );
    body.push(reasonBlock);

    // Compact diff.
    const diffBox = el("div", { className: "ac-wb-goal-diff", id: "consoleGoalDiff" });
    diffBox.append(el("h3", { text: t("wbGoalDiffTitle") }), goalDiffContentNode(task, draft));
    body.push(diffBox);

    // Preflight.
    const preflight = el("div", { className: "ac-wb-goal-preflight", id: "consoleGoalPreflight", attrs: { tabindex: "-1" } }, [
      el("h3", { text: t("wbGoalPreflightTitle") }),
      goalPreflightContentNode(task, draft),
    ]);
    body.push(preflight);

    // One primary action: Review & revise goal -> shared confirm dialog.
    body.push(
      el("div", { className: "ac-wb-actions" }, [
        uiButton({
          id: "consoleGoalSubmit",
          label: per.inFlight ? t("wbGoalSubmitting") : t("wbGoalSubmit"),
          variant: "primary",
          size: "md",
          disabled: Boolean(per.inFlight || !derived.validation.ok || derived.stale),
          attrs: {
            "data-wb-action": "goal-submit",
            "data-focus-key": "goal-submit",
            "data-primary": "true",
            "aria-busy": per.inFlight ? "true" : undefined,
          },
        }),
        uiButton({
          id: "consoleGoalReset",
          label: t("wbGoalReset"),
          variant: "ghost",
          size: "md",
          disabled: Boolean(per.inFlight),
          attrs: { "data-wb-action": "goal-reset", "data-focus-key": "goal-reset" },
        }),
      ]),
      el("p", { className: "ac-wb-hint", id: "consoleGoalSubmitHint", text: t("goalSubmitHint") })
    );

    // Advanced structured editor, collapsed by default.
    const clauseSection = (side, titleKey, rowsId) => {
      const box = el("div", { className: "ac-wb-goal-side", attrs: { "data-goal-side": side } });
      box.append(
        el("div", { className: "ac-wb-row-head" }, [
          el("h4", { text: t(titleKey) }),
          uiButton({
            label: t("wbGoalAddClause"),
            variant: "ghost",
            size: "sm",
            attrs: { "data-wb-action": "goal-add-clause", "data-side": side, "data-focus-key": `goal-add:${side}` },
          }),
        ])
      );
      const list = el("ul", { className: "ac-wb-list", id: rowsId });
      for (const [index, clause] of draft.goal[side].entries()) list.append(goalClauseRowNode(side, clause, index, false));
      if (!draft.goal[side].length) list.append(el("li", { className: "ac-wb-empty", attrs: { "data-goal-empty": side }, text: t("wbGoalNoClauses") }));
      box.append(list);
      return box;
    };
    const clausesBody = el("div", { className: "ac-disclosure-body ac-wb-goal-advanced-body" }, [
      el("p", { className: "ac-wb-hint", text: t("goalAdvancedHint") }),
    ]);
    clausesBody.append(clauseSection("allow", "wbGoalAllowTitle", "consoleGoalAllowRows"), clauseSection("deny", "wbGoalDenyTitle", "consoleGoalDenyRows"));
    const accBox = el("div", { className: "ac-wb-goal-refs", attrs: { "data-goal-refs": "acceptance" } });
    accBox.append(el("div", { className: "ac-wb-row-head" }, [
      el("h4", { text: t("wbGoalAcceptanceTitle") }),
      uiButton({ label: t("wbGoalAddRef"), variant: "ghost", size: "sm", attrs: { "data-wb-action": "goal-add-ref", "data-kind": "acceptance", "data-focus-key": "goal-add:acceptance" } }),
    ]));
    const accList = el("ul", { className: "ac-wb-list", id: "consoleGoalAcceptanceRows" });
    for (const [index, ref] of draft.goal.acceptanceRefs.entries()) {
      accList.append(el("li", { className: "ac-wb-goal-ref-row", attrs: { "data-goal-ref-row": "acceptance", "data-index": String(index) } }, [
        el("label", { className: "ac-field" }, [
          el("span", { className: "ac-field-label", text: `${t("wbGoalAcceptanceTitle")} ${index + 1}` }),
          el("input", {
            className: "ac-wb-input",
            attrs: { type: "text", "data-goal-ref": "acceptance", "data-index": String(index), "data-focus-key": `goal-ref:acceptance:${index}`, placeholder: t("wbGoalAcceptancePlaceholder"), "aria-label": `${t("wbGoalAcceptanceTitle")} ${index + 1}` },
            value: ref || "",
          }),
        ]),
        uiButton({ label: t("wbGoalRemoveRef"), variant: "ghost", size: "sm", attrs: { "data-wb-action": "goal-remove-ref", "data-kind": "acceptance", "data-index": String(index), "data-focus-key": `goal-rm:acceptance:${index}` } }),
      ]));
    }
    if (!draft.goal.acceptanceRefs.length) accList.append(el("li", { className: "ac-wb-empty", text: t("wbGoalErrAcceptance") }));
    accBox.append(accList);
    const srcBox = el("div", { className: "ac-wb-goal-refs", attrs: { "data-goal-refs": "source" } });
    srcBox.append(el("div", { className: "ac-wb-row-head" }, [
      el("h4", { text: t("wbGoalSourceTitle") }),
      uiButton({ label: t("wbGoalAddRef"), variant: "ghost", size: "sm", attrs: { "data-wb-action": "goal-add-ref", "data-kind": "source", "data-focus-key": "goal-add:source" } }),
    ]));
    const srcList = el("ul", { className: "ac-wb-list", id: "consoleGoalSourceRows" });
    for (const [index, ref] of draft.goal.sourceRefs.entries()) {
      srcList.append(el("li", { className: "ac-wb-goal-ref-row", attrs: { "data-goal-ref-row": "source", "data-index": String(index) } }, [
        el("label", { className: "ac-field" }, [
          el("span", { className: "ac-field-label", text: `${t("wbGoalSourceTitle")} ${index + 1}` }),
          el("input", {
            className: "ac-wb-input",
            attrs: { type: "text", "data-goal-ref": "source", "data-index": String(index), "data-focus-key": `goal-ref:source:${index}`, placeholder: t("wbGoalSourcePlaceholder"), "aria-label": `${t("wbGoalSourceTitle")} ${index + 1}` },
            value: ref && ref.ref ? ref.ref : "",
          }),
        ]),
        el("label", { className: "ac-field" }, [
          el("span", { className: "ac-field-label", text: `${t("wbGoalSourceTitle")} ${index + 1} locator` }),
          el("input", {
            className: "ac-wb-input",
            attrs: { type: "text", "data-goal-ref-locator": "source", "data-index": String(index), "data-focus-key": `goal-ref-locator:source:${index}`, placeholder: t("wbGoalSourceLocatorPlaceholder"), "aria-label": `${t("wbGoalSourceTitle")} ${index + 1} locator` },
            value: ref && ref.locator ? ref.locator : "",
          }),
        ]),
        uiButton({ label: t("wbGoalRemoveRef"), variant: "ghost", size: "sm", attrs: { "data-wb-action": "goal-remove-ref", "data-kind": "source", "data-index": String(index), "data-focus-key": `goal-rm:source:${index}` } }),
      ]));
    }
    if (!draft.goal.sourceRefs.length) srcList.append(el("li", { className: "ac-wb-empty", text: t("wbGoalErrSources") }));
    srcBox.append(srcList);
    clausesBody.append(accBox, srcBox);
    body.push(
      el("details", {
        className: "ac-disclosure ac-wb-goal-advanced",
        id: "consoleGoalAdvancedClauses",
        attrs: { "data-wb-disclosure": "goal-clauses", ...(draft.clausesOpen ? { open: "open" } : {}) },
      }, [
        el("summary", { className: "ac-disclosure-summary", id: "consoleGoalAdvancedClausesSummary", text: t("goalAdvancedClauses") }),
        clausesBody,
      ])
    );

    // JSON drawer (collapsed by default).
    const drawer = el("details", { className: "ac-disclosure ac-wb-goal-json", id: "consoleGoalJsonDrawer", attrs: { "data-wb-disclosure": "goal-json", "data-wb-json-drawer": "true", ...(draft.jsonOpen ? { open: "open" } : {}) } }, [
      el("summary", { className: "ac-disclosure-summary", text: t("wbGoalJsonSummary") }),
      el("div", { className: "ac-disclosure-body" }, [
        el("p", { className: "ac-wb-hint", text: t("wbGoalJsonHint") }),
        el("textarea", {
          className: "ac-wb-textarea ac-wb-mono",
          id: "consoleGoalJson",
          attrs: { rows: "10", spellcheck: "false", "data-focus-key": "goal-json", "aria-label": t("wbGoalJsonLabel") },
          value: draft.jsonText || "",
        }),
        el("div", { className: "ac-wb-actions" }, [
          uiButton({ id: "consoleGoalApplyJson", label: t("wbGoalApplyJson"), variant: "secondary", size: "md", attrs: { "data-wb-action": "goal-apply-json", "data-focus-key": "goal-apply-json" } }),
        ]),
        draft.jsonError ? el("p", { className: "ac-wb-alert ac-notice", id: "consoleGoalJsonError", attrs: { role: "alert", "data-tone": "error" }, text: draft.jsonError }) : null,
      ].filter(Boolean)),
    ]);
    body.push(drawer);

    body.push(el("p", { className: "ac-wb-status", id: "consoleGoalStatus", attrs: { role: "status", "aria-live": "polite", tabindex: "-1" }, text: per.inFlight ? t("wbGoalStatus") : "" }));
    body.push(stage3bNoticeBox("consoleGoalNotice", stage3bNoticeText(per.notice), { "data-goal-version": per.notice ? "" : "" }));
    body.push(stage3bErrorBox("consoleGoalError", "wbGoalErrorTitle", per.error));
    container.hidden = false;
    replaceChildrenClean(container, ...body);
    rememberTaskPanel("goal", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  function goalCurrentSummaryNode(task, summary, scenario, issue) {
    const wb = getWorkbench();
    const box = el("div", { className: "ac-wb-goal-current", id: "consoleGoalCurrent" });
    const clausesTotal = summary.allow.length + summary.deny.length;
    const keyText = (clauses) => {
      if (!clauses.length) return "—";
      const shown = clauses.slice(0, 2).map(clauseLabel).join(" · ");
      return clauses.length > 2 ? `${shown} ${t("goalCurrentMore", { count: clauses.length - 2 })}` : shown;
    };
    const countNode = (key, value) =>
      el("span", { className: "ac-wb-current-count", attrs: { "data-wb-goal-current": key }, text: String(value) });
    const currentOpen = Boolean(wb.disclosures && wb.disclosures["goal-current"]);
    appendClean(
      box,
      el("div", { className: "ac-wb-current-head" }, [
        el("h3", { className: "ac-wb-subtitle", text: t("goalCurrentSummaryTitle") }),
        el("span", { className: "ac-wb-current-version", attrs: { "data-wb-goal-current": "goalVersion" }, text: `v${summary.goalVersion}` }),
        el("span", { className: "ac-wb-hint", attrs: { "data-wb-goal-current": "scenario" }, text: wbSingleLine(scenario, 96) }),
        el("span", { className: "ac-wb-hint", attrs: { "data-wb-goal-current": "issue" }, text: issue ? wbSingleLine(issue.title || `${issue.repo}#${issue.numberText}`, 120) : "—" }),
      ]),
      el("p", { className: "ac-wb-current-line" }, [
        el("span", { className: "ac-wb-hint", text: `${t("goalCurrentObjective")}: ` }),
        el("span", { attrs: { "data-wb-goal-current": "instructionRef" }, text: wbSingleLine(summary.instructionRef || "—", 400) }),
      ]),
      el("p", { className: "ac-wb-current-line ac-wb-current-counts" }, [
        el("span", { className: "ac-wb-hint", text: `${t("wbGoalAllow")}: ` }), countNode("allowCount", summary.allow.length),
        el("span", { className: "ac-wb-hint", text: ` · ${t("wbGoalDeny")}: ` }), countNode("denyCount", summary.deny.length),
        el("span", { className: "ac-wb-hint", text: ` · ${t("wbGoalAcceptance")}: ` }), countNode("acceptanceCount", summary.acceptanceRefs.length),
        el("span", { className: "ac-wb-hint", text: ` · ${t("wbGoalSources")}: ` }), countNode("sourceCount", summary.sourceRefs.length),
      ]),
      el("p", { className: "ac-wb-current-line" }, [
        el("span", { className: "ac-wb-hint", text: `${t("goalCurrentKeyConstraints")}: ` }),
        el("span", { attrs: { "data-wb-goal-current": "keyAllow" }, text: `${t("wbGoalAllow")} ${keyText(summary.allow)}` }),
        el("span", { className: "ac-wb-hint", text: " · " }),
        el("span", { attrs: { "data-wb-goal-current": "keyDeny" }, text: `${t("wbGoalDeny")} ${keyText(summary.deny)}` }),
      ]),
      el("details", {
        className: "ac-disclosure ac-goal-current-details",
        id: "consoleGoalCurrentDetails",
        attrs: { "data-wb-disclosure": "goal-current", ...(currentOpen ? { open: "open" } : {}) },
      }, [
        el("summary", { className: "ac-disclosure-summary", id: "consoleGoalCurrentDetailsSummary", text: t("goalCurrentDetailsSummary", { count: String(clausesTotal) }) }),
        el("div", { className: "ac-disclosure-body" }, [
          el("p", { className: "ac-wb-current-line" }, [
            el("span", { className: "ac-wb-hint", text: `${t("wbGoalAllow")} (${summary.allow.length}): ` }),
            el("span", { attrs: { "data-wb-goal-current": "allow" }, text: summary.allow.map(clauseLabel).join(" · ") || "—" }),
          ]),
          el("p", { className: "ac-wb-current-line" }, [
            el("span", { className: "ac-wb-hint", text: `${t("wbGoalDeny")} (${summary.deny.length}): ` }),
            el("span", { attrs: { "data-wb-goal-current": "deny" }, text: summary.deny.map(clauseLabel).join(" · ") || "—" }),
          ]),
          el("p", { className: "ac-wb-current-line" }, [
            el("span", { className: "ac-wb-hint", text: `${t("wbGoalAcceptance")}: ` }),
            el("span", { attrs: { "data-wb-goal-current": "acceptance" }, text: summary.acceptanceRefs.join(", ") || "—" }),
          ]),
          el("p", { className: "ac-wb-current-line" }, [
            el("span", { className: "ac-wb-hint", text: `${t("wbGoalSources")}: ` }),
            el("span", { attrs: { "data-wb-goal-current": "sources" }, text: summary.sourceRefs.map(sourceRefLabel).join(", ") || "—" }),
          ]),
        ]),
      ])
    );
    return box;
  }

  return { renderWorkbenchGoal, refreshGoalDerivedDom };
}
