import { el } from "../core/dom.js";
import { REQUIREMENT_MAX_CHARS } from "../core/goal.js";

function button(action, text, { id, disabled, primary, attrs } = {}) {
  return el("button", {
    id, text, className: primary ? "ac-button ac-primary" : "ac-button",
    attrs: { type: "button", "data-action": `wizard-${action}`, disabled, ...attrs },
  });
}

function field(label, control) {
  return el("label", { className: "ac-wizard-label", attrs: { for: control.id } }, [
    el("span", { text: label }), control,
  ]);
}

function section(title, lines) {
  return el("section", { className: "ac-wizard-section" }, [
    el("h4", { text: title }),
    el("ul", {}, lines.map((text) => el("li", { text }))),
  ]);
}

function list(value) {
  return Array.isArray(value) ? value : [];
}

function describe(item) {
  if (typeof item === "string") return item;
  return [
    item?.message || item?.question || item?.text || item?.description || item?.fact || item?.code,
    item?.actionRef || item?.checkId || item?.criterionId,
    item?.sourceRef || item?.ref, ...list(item?.factRefs),
  ].filter(Boolean).join(" · ") || JSON.stringify(item);
}

function renderPlan(T, preview) {
  const { contract, methodProposal, effectivePolicy: policy, goal } = preview;
  const sections = [];
  const gaps = list(preview.unresolved).map(describe);
  const facts = list(preview.projectFacts).map(describe);
  const criteria = list(contract?.criteria);
  if (gaps.length) sections.push(section(T("acceptanceGaps"), gaps));
  if (criteria.length) {
    sections.push(section(T("acceptanceGoal"), criteria.map((item) => item.description)));
    const assumptions = list(contract.assumptions).map(describe);
    sections.push(section(T("acceptanceAssumptions"), assumptions.length ? assumptions : [T("wizardSummaryNone")]));
    const questions = list(contract.reviewQuestions).map(describe);
    if (questions.length) sections.push(section(T("acceptanceQuestions"), questions));
  }
  if (facts.length) sections.push(section(T("acceptanceFacts"), facts));
  const steps = list(methodProposal?.steps).map((step) => step.actionRef);
  if (methodProposal) {
    const method = methodProposal.reason || steps.join(" → ");
    if (method) sections.push(section(T("acceptanceMethod"), [method]));
  }
  if (goal) {
    const scopes = ["allow", "deny"].map((kind) => {
      const entries = list(goal[kind]).map((clause) =>
        [clause.action, clause.objectRef, ...list(clause.conditions)].filter(Boolean).join(" · "));
      return T(kind === "allow" ? "acceptanceAllow" : "acceptanceDeny", {
        entries: entries.join(", ") || T("wizardSummaryNone"),
      });
    });
    if (policy) {
      scopes.push(T("acceptanceApprovals", { count: policy.requiredApprovals }));
      if (policy.makerChecker) scopes.push(T("acceptanceIndependent"));
      if (policy.budget) scopes.push(T("acceptanceBudget", {
        calls: policy.budget.toolCalls, seconds: policy.budget.durationMs / 1000,
        cost: policy.budget.modelCostMicros,
      }));
      if (policy.allowAutoFinal === false) scopes.push(T("acceptanceManualFinal"));
    }
    sections.push(section(T("acceptanceScope"), scopes));
  }
  const checks = criteria.flatMap((item) => list(item.checks).map((check) =>
    [item.id, check.id, check.minimumEvidence, ...list(check.requiredEvidence)].join(" · ")));
  if (checks.length) {
    const coverage = list(preview.coverage).map((item) =>
      [item.checkId, item.instanceId, item.outputRef].join(" · "));
    sections.push(el("details", { className: "ac-wizard-json" }, [
      el("summary", { text: T("acceptanceEvidence") }),
      el("div", { className: "ac-wizard-json-body" }, [
        steps.length ? section(T("acceptanceSequence"), [steps.join(" → ")]) : null,
        policy?.allowedActions?.length ? section(T("acceptanceActions"), policy.allowedActions) : null,
        section(T("acceptanceChecks"), checks),
        coverage.length ? section(T("acceptanceCoverage"), coverage) : null,
      ]),
    ]));
  }
  return sections;
}

export function renderAcceptance({ T, store, state, locked, submitting }) {
  const panel = el("section", {
    id: "wizardAcceptance", className: "ac-wizard-panel",
    attrs: { "data-wizard-panel": "acceptance", tabindex: "-1" },
  });
  const title = el("div", { className: "ac-wizard-row" }, [
    el("h2", { className: "ac-wizard-section-title", text: T("wizardSimpleTitle") }),
  ]);
  if (state.mode === "OPTIONAL") {
    title.append(button("switch-advanced", T("acceptanceLegacy"), { id: "wizardSwitchAdvanced", disabled: locked }));
  }
  panel.append(
    title,
    el("p", { className: "ac-wizard-intro", text: T("acceptanceIntro") }),
    field(T("wizardSimpleRequirementLabel"), el("textarea", {
      id: "wizardRequirement", className: "ac-wizard-textarea", value: store.draft.requirement,
      attrs: {
        rows: 5, maxlength: REQUIREMENT_MAX_CHARS, placeholder: T("acceptanceExample"),
        "data-wizard-field": "requirement", disabled: locked,
      },
    })),
  );
  if (state.loading) {
    panel.append(el("p", { attrs: { role: "status" }, text: T("acceptanceLoading") }));
    return panel;
  }
  const options = el("div", { className: "ac-acceptance-options" });
  panel.append(options);
  const templates = store.scenarioPacks.filter((pack) =>
    pack.defaultInstruction && !pack.approvalPolicy?.makerChecker);
  if (templates.length) {
    options.append(field(T("acceptanceTemplates"), el("select", {
      id: "wizardAcceptanceTemplate", className: "ac-wizard-select", attrs: { disabled: locked },
    }, [
      el("option", { text: T("wizardScenarioCustomName"), attrs: { value: "" } }),
      ...templates.map((pack) => el("option", { text: pack.name || pack.id, attrs: { value: pack.id } })),
    ])));
  }
  const preview = state.preview;
  if (state.nodes.length) {
    options.append(field(T("wizardSummaryExecution"), el("select", {
      id: "wizardAcceptanceNode", className: "ac-wizard-select", attrs: { disabled: locked },
    }, state.nodes.map(({ nodeId, harness }) => el("option", {
      text: state.nodes.filter((n) => n.harness === harness).length > 1
        ? `${harness} · ${nodeId}` : harness, attrs: { value: nodeId, selected: nodeId === state.nodeId },
    })))));
  } else {
    panel.append(
      el("p", { className: "ac-inline-note", text: T("acceptanceUnavailable") }),
      button("acceptance-nodes", T("acceptanceReload")),
    );
  }
  const actions = el("div", { className: "ac-wizard-row" }, [
    button("acceptance-manual", T("acceptanceManual"), {
      disabled: locked, attrs: { "aria-expanded": String(state.manual) },
    }),
    button("acceptance-preview", T("acceptancePreview"), {
      id: "wizardAcceptancePreview", disabled: !state.nodeId || state.reading || locked, primary: !state.request,
    }),
  ]);
  if (state.manual) {
    panel.append(el("p", { className: "ac-hint", text: T("acceptanceManualHint") }));
    for (const [id, key, value] of [
      ["wizardAcceptanceCriteria", "acceptanceCriteria", state.criteria],
      ["wizardAcceptanceMethod", "acceptanceSteps", state.methodProposal],
    ]) {
      panel.append(field(T(key), el("textarea", {
        id, className: "ac-wizard-textarea ac-json", value,
        attrs: { spellcheck: "false", rows: 5, disabled: locked },
      })));
    }
  } else if (state.criteria || state.methodProposal) {
    panel.append(el("p", { className: "ac-hint", text: T("acceptanceManualApplied") }));
  }
  panel.append(actions);
  const result = el("div", { id: "wizardAcceptanceResult", className: "ac-wizard-section" });
  if (state.error) result.append(el("div", {
    className: "ac-wizard-error", attrs: { role: "alert" }, text: state.error,
  }));
  if (state.reading && !preview) {
    result.append(el("p", { attrs: { role: "status" }, text: T("acceptancePlanning") }));
  }
  if (preview) {
    const status = preview.previewState;
    if (status !== "READY" || (state.request && !state.uncertain)) {
      result.append(el("h3", {
        className: "ac-inline-note", text: T(`acceptance${status}`),
        attrs: {
          role: "status", "data-preview-state": status,
          "data-tone": state.reading || state.request ? "info" : "warning",
        },
      }));
    }
    result.append(...renderPlan(T, preview));
    if (state.manual && preview.contract?.criteria) {
      result.append(button("acceptance-copy", T("acceptanceCopy"), { disabled: locked }));
    }
    if (state.request) {
      result.append(button("acceptance-create", T(submitting ? "wizardCreating" :
        state.uncertain ? "acceptanceRetry" : "acceptanceCreate"), {
        id: "wizardAcceptanceCreate", primary: true, disabled: submitting || state.completed,
      }));
    }
  }
  panel.append(result, button("cancel", T("wizardCancel"), { disabled: submitting }));
  return panel;
}
