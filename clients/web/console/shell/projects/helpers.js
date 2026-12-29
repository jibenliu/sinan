/*
 * Shared copy and DOM helpers for the project switcher and add-project modal.
 * i18n keys stay here so the panel and modal always render identical text.
 */

import { el } from "../../core/dom.js";
import { canIncludeModule, projectKindLabelKey } from "../../core/projects.js";
import { t } from "../language.js";

export function appendNodes(parent, ...items) {
  for (const item of items) {
    if (Array.isArray(item)) {
      appendNodes(parent, ...item);
    } else if (item !== null && item !== undefined && item !== false) {
      parent.append(item);
    }
  }
}

export function kindLabel(kind) {
  return t(projectKindLabelKey(kind));
}

export function draftChoices(data) {
  const choices = data.codeDrafts.filter((item) => item.status === "ready");
  if (data.workspaceDraft) choices.push(data.workspaceDraft);
  if (data.profileDraft) choices.push(data.profileDraft);
  return choices;
}

function isModule(draft) {
  return Boolean(draft.cwd && draft.cwd !== ".");
}

export function defaultDraft(choices) {
  // Even a lone nested module needs an explicit choice of scope.
  return choices.length === 1 && !isModule(choices[0]) ? choices[0] : null;
}

const PYTHON_MARKERS = ["pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"];
const TEST_ENGINES = {
  unittest: {
    name: "Python · unittest", markers: PYTHON_MARKERS,
    files: "test*.py", requirements: "projectPythonRequirements",
  },
  pytest: {
    name: "Python · pytest", markers: [...PYTHON_MARKERS, "pytest.ini"],
    files: "test_*.py, *_test.py", requirements: "projectPytestRequirements",
  },
  "node-test": {
    name: "JavaScript · Node.js", markers: ["package.json"],
    files: "*.test.js, *.test.cjs, *.test.mjs", requirements: "projectNodeRequirements",
  },
};

const REASON_KEYS = {
  SOURCE_MISSING: "projectCodeNoSource",
  TESTS_MISSING: "projectCodeNoTests",
  RUNTIME_UNAVAILABLE: "projectCodeRuntime",
  UNSAFE_TREE: "projectCodeUnsafe",
  TOO_LARGE: "projectCodeLarge",
  READ_ONLY: "projectCodeReadOnly",
  TEST_SETUP_REQUIRED: "projectCodeSetup",
  TESTS_FAILED: "projectCodeFailed",
  TESTS_SKIPPED: "projectCodeSkipped",
  TEST_TIMEOUT: "projectCodeTimeout",
  TEST_REPORT_INVALID: "projectCodeReport",
  RUNNER_UNAVAILABLE: "projectCodeRunner",
  REFRESH_CASES_REMOVED: "projectRefreshRemoved",
};

const MANUAL_TESTS = new Map([
  ["Cargo.toml", "cargo test"], ["go.mod", "go test ./..."], ["pom.xml", "mvn test"],
  ["build.gradle", "gradle test"], ["build.gradle.kts", "gradle test"],
]);

function codeReason(draft, reason) {
  if (isModule(draft) && reason === "TOO_LARGE") return t("projectModuleLarge");
  if (draft.isolation === "operator") {
    if (reason === "TESTS_MISSING") return t("projectAdapterNoTests", { path: draft.testPaths[0] });
    if (["RUNTIME_UNAVAILABLE", "RUNNER_UNAVAILABLE"].includes(reason)) return t("projectAdapterRuntime");
  }
  return t(REASON_KEYS[reason] || "projectCodeInconclusive", {
    path: reason === "SOURCE_MISSING" ? draft.writePaths[0] : draft.testPaths[0],
    files: TEST_ENGINES[draft.engine]?.files,
  });
}

function draftName(draft, showRoot = false) {
  if (!draft.engine) {
    return t(draft.kind === "workspace" ? "projectWorkspaceDraftTitle" : "projectDraftDocument");
  }
  if (draft.label) return draft.label;
  const name = TEST_ENGINES[draft.engine].name;
  const location = isModule(draft) ? draft.cwd : showRoot ? t("projectModuleRoot") : "";
  return location ? location + " · " + name : name;
}

export function setupHints(data) {
  const hints = [];
  const modules = data.codeDrafts.some(isModule);
  const covered = new Set(data.codeDrafts.filter((item) => !isModule(item))
    .flatMap((item) => TEST_ENGINES[item.engine]?.markers || [item.marker]));
  const hintKey = ({ marker, kind }) => MANUAL_TESTS.get(marker) || kind;
  const suggested = new Set(data.suggestedChecks.filter(({ marker }) => covered.has(marker)).map(hintKey));
  let manual = false;
  if (data.codeDraftsInvalid) hints.push(t("projectCodeInvalid"));
  for (const item of data.codeDrafts) {
    if (item.status === "blocked") {
      manual = true;
      hints.push(t("projectCodeBlocked", {
        engine: draftName(item, modules), reason: codeReason(item, item.reasonCode),
      }));
    }
  }
  for (const hint of data.suggestedChecks) {
    const { marker, kind } = hint;
    const key = hintKey(hint);
    if (suggested.has(key)) continue;
    suggested.add(key);
    if (MANUAL_TESTS.has(marker)) {
      manual = true;
      hints.push(t("projectCodeManual", { marker, command: MANUAL_TESTS.get(marker) }));
    } else if (kind !== "Markdown") {
      manual = true;
      hints.push(t("projectSuggestTests", { marker, kind }));
    } else if (!data.profileDraft) {
      hints.push(t("projectSuggestDocument", { marker }));
    }
  }
  const notes = hints.map((text) => el("p", { className: modules ? "ac-hint ac-project-profile-meta" : "ac-hint", text }));
  if (manual) notes.push(el("details", { className: "ac-hint" }, [
    el("summary", { text: t("projectCodeAdvanced") }),
    el("p", { text: t("projectCodeManualSetup") }),
  ]));
  return notes;
}

export function draftPicker(choices, state, actions) {
  if (!choices.length || defaultDraft(choices)) return null;
  const modules = choices.some(isModule);
  const prompt = t(modules ? "projectChooseModule" : "projectChooseDraft");
  return el("div", {
    className: "ac-project-profile-list" + (modules && choices.length > 4 ? " ac-project-dir-list" : ""),
    attrs: { role: "radiogroup", "aria-label": prompt },
  }, [
    el("span", { className: "ac-hint", text: prompt }),
    ...choices.map((draft, index) => {
      const selected = draft === state.draft;
      const adapter = draft.isolation === "operator";
      const id = "projectDraftChoice-" + (adapter ? `adapter-${index}` : isModule(draft) ? `module-${index}`
        : draft.engine || (draft.kind === "workspace" ? "workspace" : "document"));
      const scope = modules && draft.engine && !adapter ? t("projectModuleScope", {
        write: draft.writePaths[0], tests: draft.testPaths[0],
      }) + " · " : "";
      return el("label", {
        className: "ac-project-profile-option" + (selected ? " ac-project-profile-option-selected" : ""),
        attrs: { for: id },
      }, [
        el("input", {
          id,
          attrs: {
            type: "radio", name: "projectDraftChoice", checked: selected ? "checked" : undefined,
            disabled: state.busy ? "disabled" : undefined,
          },
          on: { change: () => actions.selectDraft(draft, id) },
        }),
        el("span", { className: "ac-project-profile-copy" }, [
          el("strong", { className: isModule(draft) ? "ac-project-profile-path" : "", text: draftName(draft, modules) }),
          el("span", { className: "ac-project-profile-meta",
            text: adapter ? draft.marker + " · " + t("projectAdapterAccess")
              : draft.engine ? scope + t("projectCodeFiles", { count: draft.testFileCount })
                : draft.kind === "workspace" ? t("projectWorkspaceDraftMeta") : draft.output }),
        ]),
      ]);
    }),
  ]);
}

function relatedPicker(draft, state, actions) {
  const { related, busy, preview } = state;
  const { codeDrafts, active } = preview.data;
  const choices = codeDrafts.filter((item) => canIncludeModule([draft], item));
  if (!choices.length) return null;
  return el("div", {
    id: "projectRelatedChoices", className: "ac-project-profile-section",
    attrs: { role: "group", "aria-labelledby": "projectRelatedTitle" },
  }, [
    el("h4", { id: "projectRelatedTitle", text: t("projectRelatedTitle") }),
    el("span", { className: "ac-hint", text: t("projectRelatedHint", { write: draft.writePaths[0] }) }),
    el("div", { className: "ac-project-profile-list" + (choices.length > 4 ? " ac-project-dir-list" : "") },
      choices.map((item, index) => {
        const id = "projectRelated-" + index;
        const selected = related.includes(item);
        const required = active?.includes(item);
        const disabled = busy || required || (!selected && !canIncludeModule([draft, ...related], item));
        return el("label", {
          className: "ac-project-profile-option" + (selected ? " ac-project-profile-option-selected" : ""),
          attrs: { for: id },
        }, [
          el("input", {
            id,
            attrs: {
              type: "checkbox", name: "projectRelated", "data-related-source": item.writePaths[0],
              "data-related-engine": item.engine,
              checked: selected ? "checked" : undefined, disabled: disabled ? "disabled" : undefined,
            },
            on: { change: () => actions.toggleRelated(item, id) },
          }),
          el("span", { className: "ac-project-profile-copy" }, [
            el("strong", { className: "ac-project-profile-path", text: draftName(item, true) +
              (required ? " · " + t("projectRelatedRequired") : "") }),
            el("span", { className: "ac-project-profile-meta",
              text: item.testPaths[0] + " · " + t("projectCodeFiles", { count: item.testFileCount }) }),
            selected ? el("code", { className: "ac-project-profile-meta", text: item.command }) : null,
          ]),
        ]);
      })),
    related.length && draft.isolation === "operator" ? el("span", {
      className: "ac-hint", text: t("projectRelatedLimits", { seconds: draft.timeoutSeconds }),
    }) : null,
  ]);
}

function validationNote(draft, refreshing) {
  const { validation } = draft;
  if (!validation) return null;
  const passed = validation.status === "passed";
  const detail = passed ? t(refreshing ? "projectRefreshPassed" : "projectCodePassed")
    : codeReason(draft, validation.reasonCode);
  const scope = isModule(draft) && !validation.modules?.length ? draftName(draft) + " · " : "";
  return el("p", {
    id: "projectCodeValidation", className: "ac-inline-note",
    attrs: {
      role: passed ? "status" : "alert", tabindex: "-1",
      "data-tone": passed ? "info" : "error", "data-code-status": validation.status,
    },
    text: scope + [t("projectCodeCounts", validation), detail].join(" "),
  });
}

export function codePreview(state, actions) {
  const { draft, related, refreshProject } = state;
  const data = state.preview.data;
  const adapter = draft.isolation === "operator";
  const nested = isModule(draft);
  const { name, markers, files, requirements } = TEST_ENGINES[draft.engine] || {};
  const source = adapter ? draft.marker : nested ? draft.cwd : markers.filter((marker) =>
    data.suggestedChecks.some((hint) => hint.marker === marker)).join(", ") || "src/ + tests/";
  const limits = adapter ? "projectAdapterLimits" : nested ? "projectModuleLimits" : "projectCodeLimits";
  return el("div", {
    className: "ac-project-profile-section",
    attrs: { "data-project-code-draft": adapter ? "adapter" : draft.engine },
  }, [
    el("strong", { text: t("projectCodeTitle", { engine: draft.label || name }) }),
    el("span", { className: adapter || nested ? "ac-project-profile-meta" : "ac-hint",
      text: source + " · " + t("projectCodeFiles", { count: draft.testFileCount }) }),
    el("dl", { className: "ac-simple-target-list", id: "projectCodeScope" }, [
      el("dt", { text: t("projectCodeWrite") }),
      el("dd", { text: draft.writePaths[0] }),
      el("dt", { text: t("projectCodeTests") }),
      el("dd", { text: adapter ? draft.testPaths[0] : t("projectCodePattern", { files, path: draft.testPaths[0] }) }),
      ...(adapter ? [
        el("dt", { text: t("projectAdapterReport") }),
        el("dd", { text: draft.report === "json" ? "JSON" : "JUnit" }),
      ] : [
        el("dt", { text: t("projectCodeRequirements") }),
        el("dd", { text: t(requirements) }),
        el("dt", { text: t("projectCodeCommand") }),
        el("dd", {}, [el("code", { text: draft.command })]),
      ]),
      el("dt", { text: t("projectCodeRun") }),
      el("dd", { text: t(limits, { seconds: draft.timeoutSeconds, path: draft.cwd }) }),
    ]),
    el("p", { className: "ac-hint", text: t("projectCodeApply") }),
    el("p", { className: "ac-hint", text: t("projectCodeGeneral") }),
    draft.exampleFunction ? el("p", { className: "ac-hint ac-project-profile-meta",
      text: t("projectAdapterExample", { name: draft.exampleFunction }) }) : null,
    relatedPicker(draft, state, actions),
    validationNote(draft, Boolean(refreshProject)),
    ...(draft.validation?.modules || []).map((result, index) => {
      const item = index === 0 ? draft : related[index - 1];
      const reason = result.status === "passed" ? "" : " " + codeReason(item, result.reasonCode);
      return el("span", {
        className: "ac-project-profile-meta",
        attrs: { "data-validation-source": result.source, "data-code-status": result.status },
        text: draftName(item, true) + " · " + t("projectCodeCounts", result) + reason,
      });
    }),
    draft.validation?.changes ? el("span", {
      className: "ac-hint", id: "projectRefreshChanges", text: t("projectRefreshChanges", draft.validation.changes),
    }) : null,
    draft.validation && !adapter ? null : el("p", {
      id: "projectCodeTrust", className: "ac-inline-note", attrs: { "data-tone": "warning" },
      text: t(adapter ? "projectAdapterTrust" : "projectCodeTrust"),
    }),
    draft.validationId || (draft.validation && refreshProject) ? null : draft.validation ? el("button", {
      id: "projectInspectAgain", className: "ac-button",
      attrs: { type: "button" }, text: t("projectBrowseContinue"),
      on: { click: () => actions.loadPreview(data.path) },
    }) : el("button", {
      id: "projectValidateCode", className: "ac-button ac-primary",
      attrs: { type: "button", "aria-describedby": "projectCodeTrust projectSourcePath projectCodeScope" +
        (related.length ? " projectRelatedChoices" : "") },
      text: t(adapter ? "projectValidateAdapter" : "projectValidateCode"),
      on: { click: actions.validateDraft },
    }),
  ]);
}

export function blockingErrorMessage(item) {
  switch (item.code) {
    case "PROJECT_PATH_ALREADY_REGISTERED":
      return t("projectAlreadyRegisteredGeneric");
    case "PROJECT_PATH_OVERLAP":
      return t("projectPathOverlapGeneric");
    case "HOST_DATA_OVERLAP":
      return t("projectHostDataOverlap");
    default:
      return item.message || item.code;
  }
}

export function warningMessage(item) {
  switch (item.code) {
    case "GIT_SUBDIRECTORY_FOLDER_MODE":
      return null;
    case "FOLDER_GIT_OVERRIDE":
      return t("projectFolderOverride");
    case "FOLDER_CONTAINS_GIT_REPOS":
      return t("projectNestedRepos", { names: item.repositories.join(", ") });
    case "GIT_DIRTY":
      return t("projectGitDirty");
    case "DRAFT_READ_ONLY":
      return t("projectDraftReadOnly");
    case "DRAFT_OUTPUT_BLOCKED":
      return t("projectDraftOutputBlocked");
    case "DRAFT_UNAVAILABLE":
      return t("projectDraftInvalid");
    default:
      return item.message || item.code;
  }
}
