import { el } from "../core/dom.js";
import { REQUIREMENT_MAX_CHARS, scenarioPolicy } from "../core/goal.js";
import { badge, cleanTextLocal } from "./text.js";

// Advanced step 1. Describe the requirement or choose a scenario.
export function createRequestStep({ ui, store, agent, compiler, fields }) {
  const { T } = ui;
  const { compileStatusContent } = compiler;
  const { draftNoticeBlock, stepErrorBlock } = fields;

  function renderStep1() {
    const { draft } = store;
    const { agentDraftState } = agent;
    const { compileState } = compiler;
    const panel = el("section", {
      className: "ac-wizard-panel",
      id: "wizardPanel1",
      attrs: { "data-wizard-panel": "1", tabindex: "-1" },
    });
    panel.append(
      el("h2", {
        className: "ac-wizard-section-title",
        id: "wizardStepHeading1",
        attrs: { tabindex: "-1" },
        text: T("wizardStep1Title"),
      }),
      el("p", { className: "ac-wizard-intro", text: T("wizardStep1Subtitle") })
    );
    const textarea = el("textarea", {
      className: "ac-wizard-textarea",
      id: "wizardRequirement",
      attrs: {
        "data-wizard-field": "requirement",
        "aria-label": T("wizardRequirementLabel"),
        placeholder: T("wizardRequirementPlaceholder"),
        maxlength: String(REQUIREMENT_MAX_CHARS),
        rows: "7",
      },
      text: draft.requirement,
    });
    textarea.value = draft.requirement;
    const counter = el("span", {
      className: "ac-counter",
      id: "wizardRequirementCount",
      text: T("wizardCharCount", {
        count: draft.requirement.length,
        max: REQUIREMENT_MAX_CHARS,
      }),
    });
    counter.dataset.over =
      draft.requirement.length > REQUIREMENT_MAX_CHARS ? "true" : "false";
    panel.append(
      el("label", { className: "ac-wizard-label", attrs: { for: "wizardRequirement" } }, [
        el("span", { text: T("wizardRequirementLabel") }),
        textarea,
        el("span", { className: "ac-hint", text: T("wizardRequirementHint") }),
      ]),
      el("div", { className: "ac-wizard-row" }, [
        counter,
        el("span", {
          className: "ac-wizard-note",
          text: T("wizardNoAutoCreate"),
        }),
      ])
    );
    // Stage 25: choose an agent first, let it draft the structured contract,
    // then the human reviews the generated clauses in step 2.
    const agentBusy = agentDraftState.inFlight;
    const agentHarnessName = agentDraftState.harness === "claude" ? "Claude" : "Codex";
    const agentStatusText = agentBusy
      ? T("wizardAgentDraftBusy", { harness: agentHarnessName })
      : agentDraftState.error || agentDraftState.message || "";
    panel.append(
      el("div", { className: "ac-wizard-section", id: "wizardAgentDraftSection" }, [
        el("h3", { className: "ac-wizard-section-title", text: T("wizardAgentDraftTitle") }),
        el("p", { className: "ac-hint", text: T("wizardAgentDraftHint") }),
        el("div", { className: "ac-wizard-row" }, [
          el("button", {
            className: "ac-button ac-primary",
            id: "wizardAgentDraftCodex",
            attrs: {
              type: "button",
              "data-action": "wizard-agent-draft",
              "data-harness": "codex",
              disabled: agentBusy ? "disabled" : undefined,
            },
            text: T("wizardAgentDraftCodex"),
          }),
          el("button", {
            className: "ac-button",
            id: "wizardAgentDraftClaude",
            attrs: {
              type: "button",
              "data-action": "wizard-agent-draft",
              "data-harness": "claude",
              disabled: agentBusy ? "disabled" : undefined,
            },
            text: T("wizardAgentDraftClaude"),
          }),
        ]),
        el("span", {
          className: "ac-wizard-status",
          id: "wizardAgentDraftStatus",
          attrs: {
            role: "status",
            "aria-live": "polite",
            tabindex: "-1",
            "data-tone": agentDraftState.error ? "error" : agentBusy ? "info" : undefined,
          },
          text: agentStatusText,
        }),
      ])
    );
    // Examples
    const examples = el("div", { className: "ac-examples", id: "wizardExamples" });
    for (const index of [1, 2, 3]) {
      examples.append(
        el("button", {
          className: "ac-example-btn",
          attrs: {
            type: "button",
            "data-action": "wizard-example",
            "data-example": String(index),
            title: T(`wizardExample${index}`),
          },
          text: T(`wizardExample${index}`),
        })
      );
    }
    panel.append(
      el("div", { className: "ac-wizard-section" }, [
        el("h3", { className: "ac-wizard-section-title", text: T("wizardExamplesTitle") }),
        el("p", { className: "ac-hint", text: T("wizardExamplesHint") }),
        examples,
      ])
    );
    // Scenario cards
    const packGrid = el("div", { className: "ac-pack-grid", id: "wizardScenarioCards" });
    const customCard = el(
      "article",
      {
        className: "ac-pack-card",
        attrs: {
          "data-scenario-pack": "custom",
          "data-pack-id": "",
          "data-selected": draft.scenarioPackId ? "false" : "true",
        },
      },
      [
        el("div", { className: "ac-pack-head" }, [
          el("h3", { className: "ac-pack-name", text: T("wizardScenarioCustomName") }),
        ]),
        el("p", { className: "ac-pack-desc", text: T("wizardScenarioCustomDesc") }),
        el("div", { className: "ac-pack-meta" }, [
          el("button", {
            className: `ac-button${draft.scenarioPackId ? "" : " ac-primary"}`,
            attrs: {
              type: "button",
              "data-action": "wizard-select-scenario",
              "data-pack-id": "",
              "aria-pressed": draft.scenarioPackId ? "false" : "true",
            },
            text: draft.scenarioPackId ? T("wizardScenarioChoose") : T("wizardScenarioSelected"),
          }),
        ]),
      ]
    );
    packGrid.append(customCard);
    for (const pack of store.scenarioPacks) {
      const selected = draft.scenarioPackId === pack.id;
      const policy = scenarioPolicy(pack);
      const risk = String(pack.riskLevel || "").toUpperCase();
      const riskTone =
        risk === "HIGH" ? "blocked" : risk === "MEDIUM" ? "warning" : "idle";
      const card = el(
        "article",
        {
          className: "ac-pack-card",
          attrs: {
            "data-scenario-pack": "pack",
            "data-pack-id": pack.id,
            "data-selected": selected ? "true" : "false",
          },
        },
        [
          el("div", { className: "ac-pack-head" }, [
            el("div", {}, [
              el("h3", { className: "ac-pack-name", text: pack.name || pack.id }),
              el("span", {
                className: "ac-pack-id",
                text: `${pack.id}@${pack.version || "?"}`,
              }),
            ]),
            risk ? badge(risk, riskTone) : null,
          ].filter(Boolean)),
          el("p", { className: "ac-pack-desc", text: pack.description || "" }),
          el("p", { className: "ac-pack-policy" }, [
            el("strong", { text: `${T("wizardScenarioPolicy")}: ` }),
            el("span", {
              text: T("wizardScenarioPolicyValue", {
                maker: policy.makerChecker ? T("wizardScenarioOn") : T("wizardScenarioOff"),
                required: policy.requiredApprovals,
              }),
            }),
            draft.scenarioPackId === pack.id
              ? el("span", {
                  className: "ac-inline-note",
                  attrs: { "data-tone": "info", "data-pack-scope-note": "true" },
                  text: ` ${T("wizardScenarioHint")}`,
                })
              : null,
          ].filter(Boolean)),
          pack.acceptanceNote
            ? el("p", {
                className: "ac-pack-note",
                text: T("wizardScenarioAcceptance", { note: pack.acceptanceNote }),
              })
            : null,
          el("div", { className: "ac-pack-meta" }, [
            ...(Array.isArray(pack.tags) ? pack.tags : []).slice(0, 5).map((tag) =>
              badge(cleanTextLocal(tag), "idle")
            ),
            el("button", {
              className: `ac-button${selected ? "" : " ac-primary"}`,
              attrs: {
                type: "button",
                "data-action": "wizard-select-scenario",
                "data-pack-id": pack.id,
                "aria-pressed": selected ? "true" : "false",
              },
              text: selected ? T("wizardScenarioSelected") : T("wizardScenarioChoose"),
            }),
          ]),
        ]
      );
      packGrid.append(card);
    }
    panel.append(
      el("div", { className: "ac-wizard-section" }, [
        el("h3", { className: "ac-wizard-section-title", text: T("wizardScenarioTitle") }),
        el("p", { className: "ac-hint", text: T("wizardScenarioHint") }),
        packGrid,
      ])
    );
    // Compile row
    const statusContent = compileStatusContent();
    const compileStatus = el("span", {
      className: "ac-wizard-status",
      id: "wizardCompileStatus",
      attrs: {
        role: "status",
        "aria-live": "polite",
        tabindex: "-1",
        "data-tone": statusContent.tone,
      },
      text: statusContent.text,
    });
    panel.append(
      el("div", { className: "ac-wizard-section" }, [
        el("div", { className: "ac-compile-row" }, [
          el("button", {
            className: "ac-button ac-primary",
            id: "wizardCompileButton",
            attrs: {
              type: "button",
              "data-action": "wizard-compile",
              disabled: compileState.inFlight ? "disabled" : undefined,
              title: T("wizardCompileHint"),
            },
            text: compileState.inFlight ? T("wizardCompiling") : T("wizardCompileButton"),
          }),
          el("span", { className: "ac-hint", text: T("wizardCompileHint") }),
        ]),
        compileStatus,
        draft.fallback || compileState.error
          ? el("div", {
              className: "ac-inline-note",
              attrs: {
                "data-tone": "warning",
                "data-compiler-fallback": "true",
                tabindex: "-1",
              },
              text: `${T("wizardFallbackTitle")}: ${T("wizardFallbackBody")}`,
            })
          : null,
        draftNoticeBlock(),
      ].filter(Boolean))
    );
    panel.append(
      stepErrorBlock(),
      el("div", { className: "ac-wizard-actions" }, [
        el("button", {
          className: "ac-button ac-subtle",
          attrs: { type: "button", "data-action": "wizard-cancel" },
          text: T("wizardCancel"),
        }),
        el("div", { className: "ac-wizard-actions-primary" }, [
          el("span", { className: "ac-wizard-note", text: T("wizardStep1NextHint") }),
          el("button", {
            className: "ac-button ac-primary",
            id: "wizardNext1",
            attrs: {
              type: "button",
              "data-action": "wizard-next",
              disabled: !draft.requirement.trim() ? "disabled" : undefined,
            },
            text: T("wizardNext"),
          }),
        ]),
      ])
    );
    return panel;
  }

  return { renderStep1 };
}
