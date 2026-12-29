import { buildCreateRequest, summarizeDraft } from "../core/goal.js";
import { el } from "../core/dom.js";

// Advanced step 4. Review the request, idempotency key and submission result.
export function createReviewStep({ ui, store, checks, nodes, editor, fields, createState }) {
  const { T, bridge } = ui;
  const { currentPack } = store;
  const { rebuildPreflight, preflightBlock } = checks;
  const { harnessSelected, nodeSelectionReady, nodeNoneError, selectedNodeView } = nodes;
  const { stepErrorBlock } = fields;

  function updateCreateButton() {
    const { draft } = store;
    if (!ui.root) return;
    const button = ui.root.querySelector("#wizardCreateButton");
    if (!button) return;
    const blocked =
      !checks.preflightResult.ok ||
      draft.confirmCreate !== true ||
      createState.submitting ||
      !harnessSelected() ||
      !nodeSelectionReady();
    button.disabled = blocked;
    button.textContent = createState.submitting
      ? T("wizardCreating")
      : T("wizardCreateButton");
    const confirm = ui.root.querySelector("#wizardConfirmCreate");
    if (confirm) confirm.checked = draft.confirmCreate === true;
  }

  function updateStep4Key() {
    const { draft } = store;
    if (!ui.root) return;
    const preview = ui.root.querySelector("#wizardKeyPreview");
    if (!preview) return;
    const request = buildCreateRequest(draft, {
      scenarioPack: currentPack(),
      defaults: (bridge.getCreateDefaults && bridge.getCreateDefaults()) || {},
      clientTaskId: draft.clientTaskId,
    });
    preview.textContent = request.ok ? request.idempotencyKey : "—";
    updateCreateButton();
  }

  function summaryList(title, items, emptyKey = "wizardSummaryNone") {
    const section = el("section", { className: "ac-summary-section", attrs: { "data-summary-section": title } });
    section.append(el("h3", { text: title }));
    if (!items || !items.length) {
      section.append(el("p", { className: "ac-summary-empty", text: T(emptyKey) }));
      return section;
    }
    section.append(
      el(
        "ul",
        {},
        items.map((item) => el("li", { text: item }))
      )
    );
    return section;
  }

  function createErrorBlock() {
    if (!createState.error) {
      return el("span", { hidden: true, attrs: { "data-create-error": "empty" } });
    }
    const box = el("div", {
      className: "ac-wizard-error",
      id: "wizardCreateError",
      attrs: {
        role: "alert",
        tabindex: "-1",
        "data-create-error-code": createState.code || "",
      },
    });
    box.append(
      el("span", { className: "ac-wizard-error-title", text: T("wizardCreateErrorTitle") }),
      el("span", { text: createState.error }),
      el("div", { className: "ac-wizard-row-start" }, [
        createState.keyReused
          ? el("button", {
              className: "ac-button ac-primary",
              id: "wizardNewClientTaskId",
              attrs: { type: "button", "data-action": "wizard-new-client-task-id" },
              text: T("wizardUseNewClientTaskId"),
            })
          : null,
        el("button", {
          className: "ac-button",
          attrs: { type: "button", "data-action": "wizard-create-task" },
          text: T("wizardCreateRetry"),
        }),
        ["INVALID_REQUEST", "KEY_REUSED", "APPROVAL_POLICY_CONFLICT"].includes(createState.code)
          ? el("button", {
              className: "ac-button ac-subtle",
              attrs: { type: "button", "data-action": "wizard-fix", "data-step": "2", "data-target": "clauses" },
              text: `${T("wizardFix")} (${T("wizardStep2")})`,
            })
          : null,
      ].filter(Boolean))
    );
    return box;
  }

  function unknownFieldsOf(goal) {
    const unknown = [];
    if (!goal || typeof goal !== "object") return unknown;
    for (const key of Object.keys(goal)) {
      if (!["instructionRef", "allow", "deny", "acceptanceRefs", "sourceRefs", "sopRef"].includes(key)) {
        unknown.push(key);
      }
    }
    for (const side of ["allow", "deny"]) {
      for (const clause of Array.isArray(goal[side]) ? goal[side] : []) {
        if (!clause || typeof clause !== "object") continue;
        for (const key of Object.keys(clause)) {
          if (
            ![
              "clauseId",
              "sourceRef",
              "subject",
              "polarity",
              "objectRef",
              "action",
              "phase",
              "conditions",
              "exceptions",
              "confirmedBy",
              "verification",
            ].includes(key)
          ) {
            unknown.push(`${clause.clauseId || "?"}.${key}`);
          }
        }
      }
    }
    return unknown;
  }

  function advancedJsonBlock() {
    const { draft } = store;
    const { jsonOpen, jsonError, jsonNotice } = editor;
    const unknown = unknownFieldsOf(draft.goal);
    const details = el("details", {
      className: "ac-wizard-json",
      id: "wizardAdvancedJson",
      attrs: {
        "data-wizard-advanced-json": "true",
        open: jsonOpen ? "" : undefined,
      },
    });
    const body = el("div", { className: "ac-wizard-json-body" });
    const textarea = el("textarea", {
      className: "ac-wizard-textarea ac-json",
      id: "wizardGoalJson",
      attrs: {
        "aria-label": T("wizardAdvancedJsonTitle"),
        spellcheck: "false",
        rows: "12",
      },
    });
    textarea.value = JSON.stringify(draft.goal, null, 2);
    body.append(
      el("p", { className: "ac-hint", text: T("wizardAdvancedJsonHint") }),
      el("p", {
        className: "ac-inline-note",
        hidden: !unknown.length,
        attrs: {
          "data-tone": "warning",
          "data-json-unknown": unknown.length ? "true" : "false",
        },
        text: unknown.length
          ? `${T("wizardJsonUnknownNote")} (${unknown.join(", ")})`
          : "",
      }),
      textarea,
      el("div", { className: "ac-wizard-row-start" }, [
        el("button", {
          className: "ac-button ac-primary",
          attrs: { type: "button", "data-action": "wizard-import-json" },
          text: T("wizardImportJson"),
        }),
        el("button", {
          className: "ac-button",
          attrs: { type: "button", "data-action": "wizard-export-json" },
          text: T("wizardExportJson"),
        }),
      ]),
      jsonError
        ? el("p", { className: "ac-inline-note", attrs: { "data-tone": "error", id: "wizardJsonError" }, text: jsonError })
        : el("span", { id: "wizardJsonError", hidden: true }),
      jsonNotice
        ? el("p", { className: "ac-inline-note", attrs: { "data-tone": "info", id: "wizardJsonNotice" }, text: jsonNotice })
        : el("span", { id: "wizardJsonNotice", hidden: true })
    );
    details.append(
      el("summary", { text: T("wizardAdvancedJsonTitle") }),
      body
    );
    return details;
  }

  function renderStep4() {
    const { draft } = store;
    const { nodesState } = nodes;
    rebuildPreflight();
    const pack = currentPack();
    const summary = summarizeDraft(draft, { scenarioPack: pack });
    const request = buildCreateRequest(draft, {
      scenarioPack: pack,
      defaults: (bridge.getCreateDefaults && bridge.getCreateDefaults()) || {},
      clientTaskId: draft.clientTaskId,
    });
    const harnessReady = harnessSelected();
    const nodeReady = nodeSelectionReady();
    const nodesSettled = nodesState.status === "ok";
    const panel = el("section", {
      className: "ac-wizard-panel",
      id: "wizardPanel4",
      attrs: { "data-wizard-panel": "4", tabindex: "-1" },
    });
    panel.append(
      el("h2", {
        className: "ac-wizard-section-title",
        id: "wizardStepHeading4",
        attrs: { tabindex: "-1" },
        text: T("wizardStep4Title"),
      }),
      el("p", { className: "ac-wizard-intro", text: T("wizardStep4Subtitle") }),
      stepErrorBlock()
    );
    let nodeReadinessBlock = null;
    if (!harnessReady) {
      nodeReadinessBlock = el("div", {
        className: "ac-wizard-error",
        attrs: { role: "alert", "data-node-readiness": "blocked", "data-harness-required": "true" },
      }, [
        el("span", { text: T("wizardHarnessRequired") }),
        el("button", {
          className: "ac-button",
          attrs: { type: "button", "data-action": "wizard-fix", "data-step": "3", "data-target": "harness" },
          text: `${T("wizardFix")} (${T("wizardStep3")})`,
        }),
      ]);
    } else if (!nodesSettled) {
      nodeReadinessBlock =
        nodesState.status === "error"
          ? el("div", { className: "ac-wizard-error", attrs: { role: "alert", "data-node-readiness": "error" } }, [
              el("span", { text: `${T("wizardNodesError")} ${nodesState.error || ""}` }),
              el("button", {
                className: "ac-button",
                attrs: { type: "button", "data-action": "wizard-retry-nodes" },
                text: T("wizardNodesRetry"),
              }),
            ])
          : el("div", { className: "ac-wizard-row-start", attrs: { "data-node-readiness": "loading" } }, [
              el("p", {
                className: "ac-inline-note",
                attrs: { "data-tone": "info" },
                text: T("wizardNodesLoading"),
              }),
              el("button", {
                className: "ac-button",
                attrs: { type: "button", "data-action": "wizard-retry-nodes" },
                text: T("wizardNodesRetry"),
              }),
            ]);
    } else if (!nodeReady) {
      nodeReadinessBlock = el("div", {
        className: "ac-wizard-error",
        attrs: { role: "alert", "data-node-readiness": "blocked", "data-node-blocked": "true" },
      }, [
        el("span", { text: nodeNoneError() }),
        el("button", {
          className: "ac-button",
          attrs: { type: "button", "data-action": "wizard-fix", "data-step": "3", "data-target": "nodes" },
          text: `${T("wizardFix")} (${T("wizardStep3")})`,
        }),
      ]);
    }
    if (!checks.preflightResult.ok) {
      panel.append(preflightBlock({ includeWarnings: false, id: "wizardPreflight4" }));
    }
    const summaryEl = el("div", { className: "ac-summary", id: "wizardSummary" });
    const selectedNode = typeof selectedNodeView === "function" ? selectedNodeView() : null;
    const selectedHost =
      selectedNode && selectedNode.node && selectedNode.node.host
        ? [
            selectedNode.node.host.hostLabel,
            selectedNode.node.host.sourceLabel,
          ].filter(Boolean).join(" · ")
        : "";
    const reqSection = el("section", { className: "ac-summary-section", attrs: { "data-summary-section": "requirement" } });
    reqSection.append(
      el("h3", { text: T("wizardSummaryRequirement") }),
      el("p", { className: "ac-summary-requirement", text: summary.requirement || "—" })
    );
    summaryEl.append(
      reqSection,
      summaryList(T("wizardSummaryAllow"), summary.allowed),
      summaryList(T("wizardSummaryDeny"), summary.denied),
      summaryList(T("wizardSummaryRequirements"), summary.requirements),
      summaryList(T("wizardSummaryAcceptance"), summary.acceptanceRefs),
      summaryList(
        T("wizardSummarySourceRefs"),
        (Array.isArray(draft.goal.sourceRefs) ? draft.goal.sourceRefs : []).map((ref) =>
          typeof ref === "string" ? ref : `${ref.ref}${ref.locator ? ` (${ref.locator})` : ""}`
        )
      ),
      el("section", { className: "ac-summary-section", attrs: { "data-summary-section": "execution" } }, [
        el("h3", { text: T("wizardSummaryExecution") }),
        el("p", {
          attrs: { "data-node-summary": nodesSettled ? "ready" : nodesState.status },
          text: !harnessReady
            ? T("wizardHarnessRequired")
            : nodesSettled && nodeReady
              ? T("wizardSummaryNode", {
                  node: summary.nodeId || "—",
                  harness: summary.harness || "—",
                  mode: summary.mode || "—",
                  capability: summary.capabilityRef || "—",
                  sop: summary.sopRef || "—",
                })
              : nodesState.status === "error"
                ? T("wizardNodesError")
                : nodesState.status === "ok"
                  ? nodeNoneError()
                  : T("wizardNodesLoading"),
        }),
        el("p", {
          attrs: {
            "data-project-summary": "true",
            "data-project-id": summary.projectId || draft.projectId || "",
          },
          text: T("wizardSummaryTarget", {
            project: draft.projectId || "—",
            node: summary.nodeId || "—",
            host: selectedHost || "—",
          }),
        }),
      ]),
      el("section", { className: "ac-summary-section", attrs: { "data-summary-section": "policy" } }, [
        el("h3", { text: T("wizardSummaryPolicy") }),
        el("p", {
          text: pack
            ? T("wizardSummaryScenarioPolicy", {
                pack: pack.id,
                maker: summary.policy.makerChecker
                  ? T("wizardScenarioOn")
                  : T("wizardScenarioOff"),
                required: summary.policy.requiredApprovals,
              })
            : T("wizardSummaryCustomPolicy", {
                maker: summary.policy.makerChecker
                  ? T("wizardScenarioOn")
                  : T("wizardScenarioOff"),
                required: summary.policy.requiredApprovals,
              }),
        }),
        ...(Array.isArray(draft.questions) && draft.questions.length
          ? [
              el("p", {
                className: "ac-clause-detail",
                text: T("wizardWarnQuestions", { count: draft.questions.length }),
              }),
            ]
          : []),
      ])
    );
    const clientInput = el("input", {
      className: "ac-wizard-input",
      id: "wizardClientTaskId",
      attrs: {
        type: "text",
        value: draft.clientTaskId,
        autocomplete: "off",
        spellcheck: "false",
        maxlength: "128",
        "aria-label": T("wizardClientTaskIdLabel"),
      },
    });
    const keyPreview = el("dd", {
      id: "wizardKeyPreview",
      text: request.ok ? request.idempotencyKey : "—",
    });
    panel.append(
      summaryEl,
      el("section", { className: "ac-summary-section", attrs: { "data-summary-section": "idempotency" } }, [
        el("h3", { text: T("wizardSummaryClientId") }),
        el("label", { className: "ac-wizard-label", attrs: { for: "wizardClientTaskId" } }, [
          el("span", { text: T("wizardClientTaskIdLabel") }),
          clientInput,
          el("span", { className: "ac-hint", text: T("wizardClientTaskIdHint") }),
        ]),
        el("dl", { className: "ac-wizard-keys" }, [
          el("dt", { text: T("wizardSummaryKey") }),
          keyPreview,
        ]),
        el("div", { className: "ac-wizard-row-start" }, [
          el("button", {
            className: "ac-button ac-subtle",
            attrs: { type: "button", "data-action": "wizard-new-client-task-id" },
            text: T("wizardNewClientTaskId"),
          }),
        ]),
      ]),
      nodeReadinessBlock,
      el("section", { className: "ac-confirm-box", attrs: { "data-confirm-create": "true" } }, [
        el("label", { attrs: { for: "wizardConfirmCreate" } }, [
          el("input", {
            attrs: {
              type: "checkbox",
              id: "wizardConfirmCreate",
              "data-wizard-field": "confirm-create",
              checked: draft.confirmCreate ? "checked" : undefined,
            },
          }),
          el("span", { text: T("wizardConfirmCreate") }),
        ]),
        el("p", { className: "ac-hint", text: T("wizardConfirmCreateHint") })
      ]),
      createErrorBlock(),
      advancedJsonBlock(),
      el("p", { className: "ac-wizard-note", text: T("wizardServerAuthority") }),
      el("div", { className: "ac-wizard-actions" }, [
        el("button", {
          className: "ac-button ac-subtle",
          id: "wizardBack4",
          attrs: { type: "button", "data-action": "wizard-back" },
          text: T("wizardBack"),
        }),
        el("div", { className: "ac-wizard-actions-primary" }, [
          el("button", {
            className: "ac-button ac-primary",
            id: "wizardCreateButton",
            attrs: {
              type: "button",
              "data-action": "wizard-create-task",
              disabled:
                !checks.preflightResult.ok ||
                draft.confirmCreate !== true ||
                createState.submitting ||
                !harnessReady ||
                !nodeReady
                  ? "disabled"
                  : undefined,
            },
            text: createState.submitting ? T("wizardCreating") : T("wizardCreateButton"),
          }),
        ]),
      ])
    );
    return panel;
  }

  return { renderStep4, updateStep4Key, updateCreateButton };
}
