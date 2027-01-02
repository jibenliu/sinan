/*
 * DOM rendering for the add-project modal: header, directory browse step,
 * profile choices and target confirmation. Functions receive the current
 * modal state from the controller and report interactions through actions.
 */

import { el } from "../../core/dom.js";
import { locale, t } from "../language.js";
import {
  appendNodes,
  blockingErrorMessage,
  codePreview,
  draftChoices,
  draftPicker,
  kindLabel,
  setupHints,
  warningMessage,
} from "./helpers.js";

export function renderModalHeader(titleKey, subtitle, actions) {
  return el("div", { className: "ac-project-modal-head" }, [
    el("div", {}, [
      el("h2", {
        className: "ac-project-modal-title",
        id: "projectAddTitle",
        attrs: { tabindex: "-1" },
        text: t(titleKey),
      }),
      subtitle ? el("p", { className: "ac-project-modal-subtitle", text: subtitle }) : null,
    ]),
    el("button", {
      className: "ac-project-icon-button",
      id: "projectAddClose",
      attrs: { type: "button", "aria-label": t("projectClose"), title: t("projectClose") },
      text: "×",
      on: { click: () => actions.closeModal() },
    }),
  ]);
}

export function renderBrowseStep(dialog, state, actions) {
  const browse = state.browse;
  dialog.append(
    renderModalHeader("projectAddTitle", t("projectAddSubtitle"), actions),
    el("section", { className: "ac-project-modal-body" }, [
      el("h3", { className: "ac-project-step-title", text: t("projectBrowseTitle") }),
      el("p", { className: "ac-hint", text: t("projectDirectoryHint") }),
      el("div", { className: "ac-project-path-row" }, [
        el("input", {
          className: "ac-input",
          id: "projectBrowsePath",
          value: browse.pathInput || "",
          attrs: {
            type: "text",
            autocomplete: "off",
            spellcheck: "false",
            "aria-label": t("projectBrowsePathLabel"),
            placeholder: t("projectBrowsePathPlaceholder"),
          },
          on: {
            input: (event) => {
              if (state) state.browse.pathInput = event.target.value;
            },
            keydown: (event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                void actions.loadDirectory(state.browse.pathInput.trim());
              }
            },
          },
        }),
        el("button", {
          className: "ac-button",
          id: "projectBrowseGo",
          attrs: { type: "button" },
          text: t("projectBrowseGo"),
          on: {
            click: () => {
              if (state) void actions.loadDirectory(state.browse.pathInput.trim());
            },
          },
        }),
        el("button", {
          className: "ac-button",
          id: "projectBrowseUp",
          attrs: {
            type: "button",
            disabled: browse.parent && browse.status !== "loading" ? undefined : "disabled",
          },
          text: t("projectBrowseUp"),
          on: {
            click: () => {
              if (state && state.browse.parent) {
                void actions.loadDirectory(state.browse.parent);
              }
            },
          },
        }),
      ]),
      browse.status === "loading"
        ? el("p", { className: "ac-project-modal-note", attrs: { role: "status" }, text: t("projectBrowseLoading") })
        : null,
      browse.status === "error"
        ? el("div", { className: "ac-inline-note", attrs: { "data-tone": "error", role: "alert" } }, [
            el("span", { text: `${t("projectBrowseError")} ${browse.error || ""}`.trim() }),
            el("button", {
              className: "ac-button ac-subtle",
              attrs: { type: "button" },
              text: t("retry"),
              on: {
                click: () => {
                  if (state) void actions.loadDirectory(state.browse.pathInput || "");
                },
              },
            }),
          ])
        : null,
      browse.status === "ok"
        ? el("div", { className: "ac-project-dir-list", attrs: { role: "list" } },
            browse.entries.length
              ? browse.entries.map((entry) =>
                  el("button", {
                    className: "ac-project-dir",
                    attrs: {
                      type: "button",
                      role: "listitem",
                      "data-project-dir": entry.path,
                      "aria-label": t("projectOpenDirectory", { name: entry.name }),
                    },
                    on: {
                      click: () => {
                        if (state) void actions.loadDirectory(entry.path);
                      },
                    },
                  }, [
                    el("span", { className: "ac-project-dir-icon", attrs: { "aria-hidden": "true" }, text: "▸" }),
                    el("span", { className: "ac-project-dir-name", text: entry.name }),
                    entry.isGitRoot
                      ? el("span", { className: "ac-project-kind", attrs: { "data-kind": "git" }, text: t("projectKindGit") })
                      : null,
                  ])
                )
              : [el("p", { className: "ac-project-modal-note", text: t("projectBrowseEmpty") })]
          )
        : null,
      browse.truncated
        ? el("p", { className: "ac-hint", text: t("projectBrowseTruncated") })
        : null,
    ]),
    el("div", { className: "ac-project-modal-actions" }, [
      el("button", {
        className: "ac-button",
        attrs: { type: "button" },
        text: t("wizardCancel"),
        on: { click: () => actions.closeModal() },
      }),
      el("button", {
        className: "ac-button ac-primary",
        id: "projectBrowseContinue",
        attrs: {
          type: "button",
          disabled:
            browse.status === "ok" && browse.path ? undefined : "disabled",
        },
        text: t("projectBrowseContinue"),
        on: {
          click: () => {
            if (state && state.browse.path) {
              void actions.loadPreview(state.browse.path);
            }
          },
        },
      }),
    ])
  );
}

export function profileOption(candidate, index, state, actions) {
  const selected = state.profilePath === candidate.path;
  const radioId = `projectProfileChoice-${index}`;
  return el("label", {
    className: `ac-project-profile-option${selected ? " ac-project-profile-option-selected" : ""}`,
    attrs: { for: radioId, "data-project-profile": candidate.path },
  }, [
    el("input", {
      attrs: {
        type: "radio",
        name: "projectProfile",
        id: radioId,
        value: candidate.path,
        checked: selected ? "checked" : undefined,
        disabled: state.busy ? "disabled" : undefined,
      },
      on: {
        change: () => {
          if (!state) return;
          const previous = state.profilePath;
          const previousProfile = (state.preview.data?.profileCandidates || [])
            .find((item) => item.path === previous);
          state.profilePath = candidate.path;
          state.error = "";
          state.focusId = radioId;
          if (
            !state.projectIdTouched ||
            !state.projectId ||
            state.projectId === (previousProfile && previousProfile.projectId)
          ) {
            state.projectId = candidate.projectId || "";
            state.projectIdTouched = false;
          }
          if (!state.displayNameTouched) {
            state.displayName =
              state.preview.data?.displayName || state.displayName;
          }
          actions.renderModal();
        },
      },
    }),
    el("span", { className: "ac-project-profile-copy" }, [
      el("span", { className: "ac-project-profile-path", text: candidate.relativePath || candidate.path }),
      el("span", {
        className: "ac-project-profile-meta",
        text: t("projectProfileAssertions", {
          assertions: String(candidate.assertionCount),
          packs: String(candidate.assertionPackCount),
        }),
      }),

      el("span", {
        className: "ac-project-profile-meta",
        text: t("projectProfileModes", {
          modes: candidate.allowedModes.join(", ") || candidate.defaultMode || "auto",
        }),
      }),
    ]),
  ]);
}

function draftPreview(data, actions) {
  const draft = data.profileDraft;
  const markers = data.suggestedChecks.map(({ marker }) => marker).join(", ");
  const sections = draft.sections.map((section) => {
    const [zh, en] = section.split("|");
    return locale === "zh" ? zh : en || zh;
  }).join(locale === "zh" ? "、" : ", ");
  return el("div", {
    className: "ac-project-profile-section",
    attrs: { "data-project-profile-draft": "true" },
  }, [
    el("strong", { text: t("projectDraftTitle") }),
    markers ? el("span", { className: "ac-hint", text: t("projectDraftSource", { markers }) }) : null,
    el("div", { className: "ac-simple-target" }, [
      el("code", { text: draft.output }),
      el("p", { text: t("projectDraftChecks", { sections }) }),
      el("span", {
        className: "ac-hint",
        text: t(draft.appliedToSource ? "projectDraftStorageApplied" : "projectDraftStorage"),
      }),
    ]),
    draft.validationId
      ? el("p", {
          id: "projectDraftValidated", className: "ac-inline-note",
          attrs: { role: "status", tabindex: "-1" }, text: t("projectDraftValidated"),
        })
      : el("button", {
          id: "projectValidateDraft", className: "ac-button ac-primary",
          attrs: { type: "button" }, text: t("projectValidateDraft"),
          on: { click: actions.validateDraft },
        }),
  ]);
}

function workspacePreview(draft, actions) {
  return el("div", {
    className: "ac-project-profile-section",
    attrs: { "data-project-profile-draft": "workspace" },
  }, [
    el("strong", { text: t("projectWorkspaceDraftTitle") }),
    el("p", { className: "ac-hint", text: t("projectWorkspaceDraftChecks") }),
    el("p", { className: "ac-hint", text: t("projectWorkspaceDraftStorage") }),
    draft.validationId
      ? el("p", {
          id: "projectDraftValidated", className: "ac-inline-note",
          attrs: { role: "status", tabindex: "-1" }, text: t("projectWorkspaceDraftValidated"),
        })
      : el("button", {
          id: "projectValidateDraft", className: "ac-button ac-primary",
          attrs: { type: "button" }, text: t("projectValidateWorkspaceDraft"),
          on: { click: actions.validateDraft },
        }),
  ]);
}

export function renderRefreshStep(dialog, state, actions) {
  const { preview, refreshProject, draft, busy } = state;
  const { data, status } = preview;
  const adapter = draft?.isolation === "operator";
  const body = el("section", { className: "ac-project-modal-body" });
  body.append(el("strong", { id: "projectSourcePath", className: "ac-project-item-name", text: refreshProject.displayName }));
  if (status === "loading") {
    body.append(el("p", {
      className: "ac-project-modal-note", attrs: { role: "status" },
      text: t(preview.validating ? "projectCodeValidating" : "projectPreviewLoading"),
    }));
  } else if (status === "error") {
    body.append(el("p", {
      className: "ac-inline-note", attrs: { "data-tone": "error", role: "alert" }, text: preview.error,
    }));
  } else if (data) {
    if (data.needsCode) {
      body.append(el("p", { className: "ac-hint", id: "projectAddChecksHint", text: t("projectAddChecksHint") }));
      const choices = draftChoices(data);
      if (draft) body.append(codePreview(state, actions));
      else appendNodes(body,
        choices.length ? draftPicker(choices, state, actions)
          : el("p", { className: "ac-inline-note", attrs: { "data-tone": "warning", role: "alert" }, text: t("projectAddChecksNone") }),
        setupHints(data)
      );
    } else {
      body.append(el("div", { className: "ac-project-selected-path", id: "projectRefreshCurrent" }, [
        el("span", { text: t("projectRefreshCurrent", { count: data.previousCount }) }),
        el("code", { text: data.activeSources.join(", ") }),
      ]));
      if (data.changedSources?.length) {
        body.append(el("p", { className: "ac-inline-note", id: "projectChangedTests",
          text: t("projectChangedTests", { paths: data.changedSources.join(", ") }) }));
      }
      if (draft) body.append(codePreview(state, actions));
      else appendNodes(body,
        el("p", { className: "ac-inline-note", attrs: { "data-tone": "warning", role: "alert" }, text: t("projectRefreshScope") }),
        setupHints(data)
      );
    }
  }
  const addChecks = data?.needsCode === true;
  dialog.append(
    renderModalHeader(
      addChecks ? "projectAddChecksTitle" : "projectRefreshTitle",
      t(addChecks ? "projectAddChecksSubtitle" : "projectRefreshSubtitle"),
      actions,
    ),
    body,
    el("div", { className: "ac-project-modal-actions" }, [
      el("button", {
        className: "ac-button", attrs: { type: "button", disabled: busy ? "disabled" : undefined },
        text: t("wizardCancel"), on: { click: () => actions.closeModal() },
      }),
      status === "loading" ? null : el("button", {
        id: "projectInspectAgain", className: "ac-button",
        attrs: { type: "button", disabled: busy ? "disabled" : undefined },
        text: t("projectRefreshScan"), on: { click: () => actions.loadPreview() },
      }),
      el("button", {
        id: "projectRefreshApply", className: "ac-button ac-primary",
        attrs: {
          type: "button", disabled: busy || !draft?.validationId ? "disabled" : undefined,
          "aria-describedby": adapter ? "projectCodeTrust projectSourcePath projectCodeScope" : undefined,
        },
        text: t(busy ? "projectRefreshApplying"
          : addChecks ? "projectAddChecksApply" : adapter ? "projectRefreshAdapter" : "projectRefreshApply"),
        on: { click: actions.applyRefresh },
      }),
    ])
  );
}

export function renderOutputStep(dialog, state, actions) {
  const { outputProject, output } = state;
  const body = el("section", { className: "ac-project-modal-body" }, [
    el("strong", { id: "projectOutputProject", className: "ac-project-item-name", text: outputProject.displayName }),
    el("label", { className: "ac-wizard-label", attrs: { for: "projectOutputApply" } }, [
      el("span", { text: t("projectOutputApply") }),
      el("input", {
        id: "projectOutputApply",
        attrs: {
          type: "checkbox",
          checked: output.applyToSource ? "checked" : undefined,
          disabled: state.busy ? "disabled" : undefined,
        },
        on: {
          change: (event) => {
            if (!state) return;
            output.applyToSource = event.target.checked === true;
          },
        },
      }),
      el("span", { className: "ac-hint", text: t("projectOutputApplyHint") }),
    ]),
    el("label", { className: "ac-wizard-label", attrs: { for: "projectOutputDirectory" } }, [
      el("span", { text: t("projectOutputDirectory") }),
      el("input", {
        className: "ac-input",
        id: "projectOutputDirectory",
        value: output.directory,
        attrs: {
          type: "text",
          autocomplete: "off",
          spellcheck: "false",
          placeholder: output.defaultDirectory,
          disabled: state.busy ? "disabled" : undefined,
        },
        on: {
          input: (event) => {
            if (state) output.directory = event.target.value;
          },
        },
      }),
      el("span", { className: "ac-hint", text: t("projectOutputDirectoryHint") }),
    ]),
    el("p", { className: "ac-hint", id: "projectOutputDefault", text: t("projectOutputDefault", { path: output.defaultDirectory }) }),
    output.directory
      ? el("p", { className: "ac-hint", id: "projectOutputCurrent", text: t("projectOutputCurrent", { path: output.effectiveDirectory }) })
      : null,
    state.error
      ? el("p", { className: "ac-inline-note", attrs: { "data-tone": "error", role: "alert" }, id: "projectOutputError", text: state.error })
      : null,
  ]);
  dialog.append(
    renderModalHeader("projectOutputTitle", t("projectOutputSubtitle"), actions),
    body,
    el("div", { className: "ac-project-modal-actions" }, [
      el("button", {
        className: "ac-button",
        attrs: { type: "button", disabled: state.busy ? "disabled" : undefined },
        text: t("wizardCancel"),
        on: { click: () => actions.closeModal() },
      }),
      el("button", {
        className: "ac-button ac-primary",
        id: "projectOutputSave",
        attrs: { type: "button", disabled: state.busy ? "disabled" : undefined },
        text: t(state.busy ? "projectOutputSaving" : "projectOutputSave"),
        on: { click: () => { void actions.saveOutput(); } },
      }),
    ])
  );
}

export function renderTestSetupStep(dialog, state, actions) {
  const { testSetupProject, testSetup } = state;
  const timeout = Number(testSetup.timeoutSeconds);
  const invalid = testSetup.enabled && (
    !testSetup.command.trim() || !Number.isInteger(timeout) || timeout < 1 || timeout > 600
  );
  const body = el("section", { className: "ac-project-modal-body" }, [
    el("strong", { id: "projectTestSetupProject", className: "ac-project-item-name", text: testSetupProject.displayName }),
    el("p", { className: "ac-inline-note", attrs: { "data-tone": "warning", role: "alert" }, text: t("projectTestSetupWarning") }),
    el("label", { className: "ac-wizard-label", attrs: { for: "projectTestSetupEnabled" } }, [
      el("span", { text: t("projectTestSetupEnabled") }),
      el("input", {
        id: "projectTestSetupEnabled",
        attrs: {
          type: "checkbox",
          checked: testSetup.enabled ? "checked" : undefined,
          disabled: state.busy ? "disabled" : undefined,
        },
        on: {
          change: (event) => {
            if (!state) return;
            testSetup.enabled = event.target.checked === true;
            if (!testSetup.enabled) testSetup.confirmed = false;
            actions.renderModal();
          },
        },
      }),
      el("span", { className: "ac-hint", text: t("projectTestSetupEnabledHint") }),
    ]),
    ...(testSetup.enabled ? [
      el("label", { className: "ac-wizard-label", attrs: { for: "projectTestSetupCommand" } }, [
        el("span", { text: t("projectTestSetupCommand") }),
        el("input", {
          className: "ac-input",
          id: "projectTestSetupCommand",
          value: testSetup.command,
          attrs: {
            type: "text",
            autocomplete: "off",
            spellcheck: "false",
            placeholder: t("projectTestSetupCommandPlaceholder"),
            disabled: state.busy ? "disabled" : undefined,
          },
          on: {
            input: (event) => {
              if (state) testSetup.command = event.target.value;
            },
          },
        }),
        el("span", { className: "ac-hint", text: t("projectTestSetupCommandHint") }),
      ]),
      el("label", { className: "ac-wizard-label", attrs: { for: "projectTestSetupTimeout" } }, [
        el("span", { text: t("projectTestSetupTimeout") }),
        el("input", {
          className: "ac-input",
          id: "projectTestSetupTimeout",
          value: testSetup.timeoutSeconds,
          attrs: {
            type: "number",
            min: "1",
            max: "600",
            step: "1",
            disabled: state.busy ? "disabled" : undefined,
          },
          on: {
            input: (event) => {
              if (state) testSetup.timeoutSeconds = event.target.value;
            },
          },
        }),
        el("span", { className: "ac-hint", text: t("projectTestSetupTimeoutHint") }),
      ]),
      el("label", { className: "ac-wizard-label", attrs: { for: "projectTestSetupConfirm" } }, [
        el("span", { text: t("projectTestSetupConfirm") }),
        el("input", {
          id: "projectTestSetupConfirm",
          attrs: {
            type: "checkbox",
            checked: testSetup.confirmed ? "checked" : undefined,
            disabled: state.busy ? "disabled" : undefined,
          },
          on: {
            change: (event) => {
              if (!state) return;
              testSetup.confirmed = event.target.checked === true;
              actions.renderModal();
            },
          },
        }),
      ]),
    ] : []),
    state.error
      ? el("p", { className: "ac-inline-note", attrs: { "data-tone": "error", role: "alert" }, id: "projectTestSetupError", text: state.error })
      : null,
  ]);
  dialog.append(
    renderModalHeader("projectTestSetupTitle", t("projectTestSetupSubtitle"), actions),
    body,
    el("div", { className: "ac-project-modal-actions" }, [
      el("button", {
        className: "ac-button",
        attrs: { type: "button", disabled: state.busy ? "disabled" : undefined },
        text: t("wizardCancel"),
        on: { click: () => actions.closeModal() },
      }),
      el("button", {
        className: "ac-button ac-primary",
        id: "projectTestSetupSave",
        attrs: {
          type: "button",
          disabled: state.busy || invalid || (testSetup.enabled && !testSetup.confirmed)
            ? "disabled"
            : undefined,
        },
        text: t(state.busy ? "projectTestSetupSaving" : "projectTestSetupSave"),
        on: { click: () => { void actions.saveTestSetup(); } },
      }),
    ])
  );
}

export function renderResetStep(dialog, state, actions) {
  const { resetProject, reset } = state;
  const removing = resetProject.kind === "remove-tests";
  const body = el("section", { className: "ac-project-modal-body" }, [
    el("strong", {
      id: "projectResetProject",
      className: "ac-project-item-name",
      text: resetProject.displayName,
    }),
    el("p", {
      className: "ac-inline-note",
      attrs: { "data-tone": "warning", role: "alert" },
      text: t("projectResetWarning"),
    }),
    el("label", { className: "ac-wizard-label", attrs: { for: "projectResetConfirm" } }, [
      el("span", { text: t("projectResetConfirm") }),
      el("input", {
        id: "projectResetConfirm",
        attrs: {
          type: "checkbox",
          checked: reset.confirmed ? "checked" : undefined,
          disabled: state.busy ? "disabled" : undefined,
        },
        on: {
          change: (event) => {
            if (!state) return;
            reset.confirmed = event.target.checked === true;
            actions.renderModal();
          },
        },
      }),
    ]),
    state.error
      ? el("p", {
          className: "ac-inline-note",
          attrs: { "data-tone": "error", role: "alert", id: "projectResetError" },
          text: state.error,
        })
      : null,
  ]);
  dialog.append(
    renderModalHeader(
      removing ? "projectResetTestsTitle" : "projectResetWorkspaceTitle",
      t(removing ? "projectResetTestsSubtitle" : "projectResetWorkspaceSubtitle"),
      actions
    ),
    body,
    el("div", { className: "ac-project-modal-actions" }, [
      el("button", {
        className: "ac-button",
        attrs: { type: "button", disabled: state.busy ? "disabled" : undefined },
        text: t("wizardCancel"),
        on: { click: () => actions.closeModal() },
      }),
      el("button", {
        className: "ac-button ac-primary",
        id: "projectResetSave",
        attrs: {
          type: "button",
          disabled: state.busy || !reset.confirmed ? "disabled" : undefined,
        },
        text: t(
          state.busy
            ? "projectResetSaving"
            : removing
              ? "projectResetTestsSave"
              : "projectResetWorkspaceSave"
        ),
        on: { click: () => { void actions.saveResetProfile(); } },
      }),
    ])
  );
}

export function renderConfirmStep(dialog, state, actions) {
  const preview = state.preview;
  const data = preview.data;
  const choices = data ? draftChoices(data) : [];
  const automatic = choices.length || data?.codeDrafts.length || data?.codeDraftsInvalid;
  const adapter = state.draft?.isolation === "operator";
  const body = el("section", { className: "ac-project-modal-body" });
  const path = data ? data.path : state.browse.path;
  appendNodes(
    body,
    el("p", { id: "projectSourcePath", className: "ac-project-selected-path", attrs: { "data-project-path": path } }, [
      el("span", { className: "ac-project-selected-label", text: t("projectConfirmPath") }),
      el("code", { text: path }),
    ])
  );
  if (preview.status === "loading") {
    body.append(el("p", { className: "ac-project-modal-note", attrs: { role: "status" },
      text: t(preview.code ? "projectCodeValidating" : preview.validating ? "projectDraftValidating" : "projectPreviewLoading") }));
  } else if (preview.status === "error") {
    body.append(
      el("div", { className: "ac-inline-note", attrs: { "data-tone": "error", role: "alert" } }, [
        el("span", { text: preview.error || t("projectPreviewError") }),
        el("button", {
          id: "projectInspectAgain",
          className: "ac-button ac-subtle",
          attrs: { type: "button" },
          text: t("projectBrowseContinue"),
          on: { click: () => { if (state) void actions.loadPreview(path); } },
        }),
      ])
    );
  } else if (data) {
    const validCandidates = data.profileCandidates.filter((item) => item.valid);
    const invalidCandidates = data.profileCandidates.filter((item) => !item.valid);
    appendNodes(
      body,
      el("div", { className: "ac-project-preview-summary" }, [
        el("div", { className: "ac-project-preview-row" }, [
          el("span", { className: "ac-project-preview-label", text: t("projectConfirmKind") }),
          el("span", { className: "ac-project-kind", attrs: { "data-kind": data.kind }, text: kindLabel(data.kind) }),
        ]),
        data.git.remoteIdentity
          ? el("div", { className: "ac-project-preview-row" }, [
              el("span", { className: "ac-project-preview-label", text: t("projectGitRemoteLabel") }),
              el("span", { text: data.git.remoteIdentity }),
            ])
          : null,
        data.git.root
          ? el("div", { className: "ac-project-preview-row" }, [
              el("span", { className: "ac-project-preview-label", text: t("projectGitRootLabel") }),
              el("code", { text: data.git.root }),
            ])
          : null,
      ]),
      data.requiresFolderMode
        ? el("p", { className: "ac-inline-note", attrs: { "data-tone": "warning" }, text: t("projectFolderMode") })
        : null,
      data.blockingErrors.map((item) =>
        el("p", { className: "ac-inline-note", attrs: { "data-tone": "error", "data-project-blocking": item.code }, text: blockingErrorMessage(item) })
      ),
      data.warnings.map((item) => {
        const message = warningMessage(item);
        return message
          ? el("p", {
              className: "ac-inline-note",
              attrs: { "data-tone": "warning", "data-project-warning": item.code },
              text: message,
            })
          : null;
      }),
      el("div", { className: "ac-project-profile-section" }, [
        el("h4", { text: t(automatic ? "projectDetected" : "projectProfileTitle") }),
        ...setupHints(data),
        draftPicker(choices, state, actions),
        state.draft?.engine ? codePreview(state, actions)
          : state.draft?.kind === "workspace" ? workspacePreview(state.draft, actions)
            : state.draft ? draftPreview(data, actions) : null,
        choices.length ? null : el("p", { className: "ac-hint", text: t("projectProfileHint") }),
        choices.length ? null : validCandidates.length
          ? el("div", { className: "ac-project-profile-list", attrs: { role: "radiogroup", "aria-label": t("projectProfileTitle") } },
              validCandidates.map((candidate, index) => profileOption(candidate, index, state, actions))
            )
          : el("div", { className: "ac-inline-note", attrs: { "data-tone": "warning", "data-project-profile-required": "true" } }, [
              el("strong", { text: t("projectProfileRequired") }),
              !automatic && !data.blockingErrors.length && !invalidCandidates.length && !data.suggestedChecks.length
                ? el("p", { text: t("projectDraftNoMarkers") })
                : null,
              el("span", { text: t("projectProfileRequiredHint") }),
            ]),
        ...invalidCandidates.map((candidate) =>
          el("p", {
            className: "ac-project-profile-invalid",
            attrs: { "data-project-profile-invalid": candidate.path },
            text: `${candidate.relativePath || candidate.path}: ${candidate.error?.message || t("projectProfileInvalid")}`,
          })
        ),
      ]),
      el("div", { className: "ac-project-profile-section" }, [
        el("label", { className: "ac-wizard-label", attrs: { for: "projectAddName" } }, [
          el("span", { text: t("projectConfirmName") }),
          el("input", {
            className: "ac-input",
            id: "projectAddName",
            value: state.displayName,
            attrs: { type: "text", autocomplete: "off", maxlength: "80", disabled: state.busy ? "disabled" : undefined },
            on: {
              input: (event) => {
                if (!state) return;
                state.displayName = event.target.value;
                state.displayNameTouched = true;
              },
            },
          }),
        ]),
      ]),
      automatic ? null : el("details", { className: "ac-project-advanced" }, [
        el("summary", { text: t("projectAdvancedOptions") }),
        el("label", { className: "ac-wizard-label", attrs: { for: "projectAddId" } }, [
          el("span", { text: t("projectConfirmId") }),
          el("input", {
            className: "ac-input",
            id: "projectAddId",
            value: state.projectId,
            attrs: {
              type: "text",
              autocomplete: "off",
              spellcheck: "false",
              placeholder: t("projectConfirmIdPlaceholder"),
            },
            on: {
              input: (event) => {
                if (!state) return;
                state.projectId = event.target.value;
                state.projectIdTouched = true;
              },
            },
          }),
        ]),
        el("label", { className: "ac-wizard-label", attrs: { for: "projectAddNodeId" } }, [
          el("span", { text: t("projectConfirmNodeId") }),
          el("input", {
            className: "ac-input",
            id: "projectAddNodeId",
            value: state.nodeId,
            attrs: { type: "text", autocomplete: "off", spellcheck: "false", placeholder: t("projectConfirmNodeIdPlaceholder") },
            on: {
              input: (event) => {
                if (!state) return;
                state.nodeId = event.target.value;
              },
            },
          }),
          el("span", { className: "ac-hint", text: t("projectConfirmNodeIdHint") }),
        ]),
      ]),
      state.error
        ? el("p", { className: "ac-inline-note", attrs: { "data-tone": "error", role: "alert" }, text: state.error })
        : null
    );
  }
  dialog.append(
    renderModalHeader("projectConfirmTitle", t("projectConfirmSubtitle"), actions),
    body,
    el("div", { className: "ac-project-modal-actions" }, [
      el("button", {
        className: "ac-button",
        id: "projectAddBack",
        attrs: { type: "button", disabled: state.busy ? "disabled" : undefined },
        text: t("projectBack"),
        on: {
          click: () => {
            if (!state || state.busy) return;
            state.step = "browse";
            state.draft = null;
            state.preview = { status: "idle", data: null, error: "" };
            state.error = "";
            state.focusPending = true;
            actions.renderModal();
          },
        },
      }),
      el("button", {
        className: "ac-button",
        attrs: { type: "button", disabled: state.busy ? "disabled" : undefined },
        text: t("wizardCancel"),
        on: { click: () => actions.closeModal() },
      }),
      el("button", {
        className: "ac-button ac-primary",
        id: "projectAddSubmit",
        attrs: {
          type: "button",
          "aria-describedby": adapter ? "projectCodeTrust projectSourcePath projectCodeScope" : undefined,
          disabled:
            state.busy || !((data?.canAdd && state.profilePath) || state.draft?.validationId) || preview.status !== "ready"
              ? "disabled"
              : undefined,
        },
        text: t(state.busy ? "projectAdding" : adapter ? "projectConfirmAdapter"
          : state.draft?.engine ? "projectConfirmCode"
            : state.draft?.kind === "workspace" ? "projectConfirmWorkspace"
              : state.draft ? "projectConfirmDraft" : "projectAddSubmit"),
        on: { click: () => { void actions.submitAdd(); } },
      }),
    ])
  );
}
