import { clearCreateError } from "./submit.js";
import { preflight } from "../core/goal.js";
import { el } from "../core/dom.js";

const ERROR_KEYS = {
  REQUIREMENT_REQUIRED: "wizardErrRequirementRequired",
  REQUIREMENT_TOO_LONG: "wizardErrRequirementTooLong",
  REQUIREMENT_CONTROL_CHARS: "wizardErrRequirementControlChars",
  GOAL_MISSING: "wizardErrNoClauses",
  UNSUPPORTED_GOAL_FIELD: "wizardErrUnsupportedGoalField",
  UNKNOWN_GOAL_FIELD: "wizardErrUnknownGoalField",
  UNKNOWN_CLAUSE_FIELD: "wizardErrUnknownClauseField",
  UNKNOWN_SOURCE_REF_FIELD: "wizardErrUnknownSourceRefField",
  INSTRUCTION_REQUIRED: "wizardErrInstruction",
  INSTRUCTION_TOO_LONG: "wizardErrInstruction",
  INSTRUCTION_CONTROL_CHARS: "wizardErrInstructionControlChars",
  INVALID_SOP_REF: "wizardErrSop",
  CLAUSES_NOT_ARRAY: "wizardErrClauseList",
  TOO_MANY_CLAUSES: "wizardErrTooManyClauses",
  CLAUSE_INVALID: "wizardErrNoClauses",
  CLAUSE_FIELD_INVALID: "wizardErrClauseField",
  CLAUSE_SUBJECT_INVALID: "wizardErrClauseSubject",
  CLAUSE_POLARITY_INVALID: "wizardErrClausePolarity",
  CLAUSE_LIST_INVALID: "wizardErrClauseList",
  CLAUSE_LIST_ITEM_INVALID: "wizardErrClauseList",
  DUPLICATE_CLAUSE_ID: "wizardErrDuplicateClause",
  UNMAPPED_OBJECT: "wizardErrUnmapped",
  AMBIGUOUS_OBJECT: "wizardErrAmbiguous",
  ABSOLUTE_PATH: "wizardErrAbsolute",
  PATH_TRAVERSAL: "wizardErrTraversal",
  UNSAFE_PATH: "wizardErrUnsafe",
  DUPLICATE_OBJECT: "wizardErrDuplicateObject",
  ALLOW_DENY_CONFLICT: "wizardErrConflict",
  OUT_OF_SCOPE_PATH: "wizardErrOutOfScope",
  MISSING_ACCEPTANCE: "wizardErrMissingAcceptance",
  ACCEPTANCE_TOO_MANY: "wizardErrAcceptance",
  ACCEPTANCE_INVALID: "wizardErrAcceptance",
  ACCEPTANCE_DUPLICATE: "wizardErrAcceptance",
  MISSING_SOURCE_REFS: "wizardErrSourceRefs",
  SOURCE_REFS_TOO_MANY: "wizardErrSourceRefs",
  SOURCE_REF_INVALID: "wizardErrSourceRefs",
  TOO_MANY_REQUIREMENTS: "wizardErrRequirements",
  REQUIREMENT_CLAUSE_INVALID: "wizardErrRequirements",
  NO_CLAUSES: "wizardErrNoClauses",
  CLIENT_TASK_ID_REQUIRED: "wizardErrClientTaskId",
  CLIENT_TASK_ID_INVALID: "wizardErrClientTaskId",
  PROJECT_INVALID: "wizardErrProject",
  NODE_REQUIRED: "wizardErrNodeRequired",
  HARNESS_REQUIRED: "wizardErrHarnessRequired",
  EXECUTION_FIELD_INVALID: "wizardErrExecutionField",
  SCENARIO_UNAVAILABLE: "wizardErrScenarioUnavailable",
  RECOMPILE_REQUIRED: "wizardErrRecompileRequired",
};

const WARNING_KEYS = {
  UNRESOLVED_QUESTIONS: "wizardWarnQuestions",
  COMPILER_FALLBACK: "wizardWarnFallback",
  REQUIREMENTS_GUIDANCE_ONLY: "wizardWarnRequirements",
  SCENARIO_POLICY_AUTHORITATIVE: "wizardWarnScenario",
};

// Both modes validate the same draft and read the same preflight result.
export function createWizardPreflight({ ui, store, createState }) {
  const { T } = ui;
  const { scheduleSave, selectedPack } = store;

  let preflightResult = { errors: [], warnings: [], ok: false };

  function markChanged({ stepError: nextStepError = "", resetCreate = true } = {}) {
    const { draft } = store;
    draft.confirmCreate = false;
    if (resetCreate) {
      clearCreateError(createState);
    }
    if (nextStepError !== undefined) ui.stepError = nextStepError;
    draft.fallback = draft.compiler && draft.compiler.fallback === true;
    rebuildPreflight();
    scheduleSave();
  }

  function messageForError(error) {
    const code = error && error.code ? error.code : "";
    const key = ERROR_KEYS[code] || "wizardErrGeneric";
    const params = {
      ...(error && error.params ? error.params : {}),
      code: code || "ERROR",
      details: error && error.params ? JSON.stringify(error.params) : "",
      clauseIds: error && error.params && Array.isArray(error.params.clauseIds)
        ? error.params.clauseIds.join(", ")
        : "",
      allowClauseIds:
        error && error.params && Array.isArray(error.params.allowClauseIds)
          ? error.params.allowClauseIds.join(", ")
          : "",
      denyClauseIds:
        error && error.params && Array.isArray(error.params.denyClauseIds)
          ? error.params.denyClauseIds.join(", ")
          : "",
    };
    return T(key, params);
  }

  function messageForWarning(warning) {
    const key = WARNING_KEYS[warning && warning.code] || "wizardErrGeneric";
    return T(key, {
      ...(warning && warning.params ? warning.params : {}),
      details: "",
      code: warning && warning.code ? warning.code : "WARNING",
    });
  }

  function errorFixLabel(fix) {
    return fix && fix.step ? `${T("wizardFix")} (${T(`wizardStep${fix.step}`)})` : T("wizardFix");
  }

  function rebuildPreflight() {
    const { draft } = store;
    preflightResult = preflight(draft, { scenarioPack: selectedPack() });
    return preflightResult;
  }

  function errorListBlock(errors) {
    if (!errors || !errors.length) return null;
    const list = el("ul", { className: "ac-preflight-list" });
    for (const error of errors) {
      const item = el(
        "li",
        {
          className: "ac-preflight-item",
          attrs: { "data-preflight-item": "error", "data-severity": "error", "data-code": error.code },
        },
        [
          el("span", { className: "ac-preflight-text", text: messageForError(error) }),
          error.fix
            ? el("button", {
                className: "ac-button ac-subtle",
                attrs: {
                  type: "button",
                  "data-action": "wizard-fix",
                  "data-step": String(error.fix.step || 2),
                  "data-target": error.fix.target || "",
                  "data-clause-id": error.fix.clauseId || "",
                },
                text: errorFixLabel(error.fix),
              })
            : null,
        ].filter(Boolean)
      );
      list.append(item);
    }
    return list;
  }

  function warningListBlock(warnings) {
    if (!warnings || !warnings.length) return null;
    const list = el("ul", { className: "ac-preflight-list" });
    for (const warning of warnings) {
      list.append(
        el("li", {
          className: "ac-preflight-item",
          attrs: {
            "data-preflight-item": "warning",
            "data-severity": "warning",
            "data-code": warning.code || "",
          },
          text: messageForWarning(warning),
        })
      );
    }
    return list;
  }

  function preflightBlock({ includeWarnings = true, id = "wizardPreflight" } = {}) {
    rebuildPreflight();
    const section = el("section", {
      className: "ac-preflight",
      id,
      attrs: {
        tabindex: "-1",
        "data-preflight": "true",
        "data-ok": preflightResult.ok ? "true" : "false",
        "data-state": preflightResult.ok ? "ok" : "blocked",
      },
    });
    section.append(
      el("h3", { className: "ac-preflight-title", text: T("wizardPreflightTitle") })
    );
    if (preflightResult.ok) {
      section.append(
        el("p", { className: "ac-inline-note", attrs: { "data-tone": "info" }, text: T("wizardPreflightOk") })
      );
    } else {
      section.append(
        el("p", {
          className: "ac-inline-note",
          attrs: { "data-tone": "error" },
          text: T("wizardPreflightBlocked", { count: preflightResult.errors.length }),
        }),
        errorListBlock(preflightResult.errors)
      );
    }
    const warnCount = includeWarnings ? preflightResult.warnings.length : 0;
    if (warnCount) {
      section.append(
        el("p", {
          className: "ac-inline-note",
          attrs: { "data-tone": "warning" },
          text: T("wizardPreflightWarnings", { count: warnCount }),
        }),
        warningListBlock(preflightResult.warnings)
      );
    }
    return section;
  }

  return {
    markChanged,
    rebuildPreflight,
    preflightBlock,
    get preflightResult() { return preflightResult; },
  };
}
