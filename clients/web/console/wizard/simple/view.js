/*
 * Simple-mode wizard DOM view: requirement/agent-draft step, delivery,
 * development-session and material fields, and the review panel with editable
 * acceptance choices. Pure rendering over the controller state exposed by
 * `createSimpleMode`; no network, storage or state mutation of its own.
 */

import { el } from "../../core/dom.js";
import { REQUIREMENT_MAX_CHARS } from "../../core/goal.js";
import { simplePathMatchesAllow } from "./acceptance.js";
import { sessionOptionLabel } from "./sessions.js";

export function createSimpleView({
  ui, store, nodes, fields, checks, createState, readAgentDraft, state, api,
}) {
  const { T, render } = ui;
  const { harnessSelected, loadNodes, selectedNodeView } = nodes;
  const { agentAssumptionsBlock } = fields;
  const { rebuildPreflight } = checks;
  const {
    simpleReviewReady, simpleAcceptanceValue, simpleAcceptanceCatalog,
    simpleAcceptanceFacts, autoSelectSimpleAcceptance, loadDeliveryProfiles,
    loadDevelopmentSessions, analysisDefaultPath, simpleAnalysisOutputPath,
  } = api;

  function simpleErrorBlock() {
    const { simpleError } = state;
    const message = simpleError || createState.error || ui.stepError;
    if (!message) return null;
    return el("div", { className: "ac-wizard-error", attrs: { role: "alert", "data-simple-create-error": "true" } }, [
      el("span", { text: message }),
    ]);
  }

  function simpleDeliveryFields() {
    const {
      simpleDelivery, simpleDevelopmentSession, simpleSessions, simpleSessionsState,
      simpleAnalysisPath, simpleMaterialText, simpleMaterialErrors, simpleMaterialStatus,
    } = state;
    const select = el("select", {
      className: "ac-wizard-select",
      id: "wizardSimpleDelivery",
      attrs: { "data-wizard-field": "delivery" },
    }, [
      el("option", { text: T("wizardSimpleDeliveryCode"), attrs: { value: "code" } }),
      el("option", { text: T("wizardSimpleDeliveryAnalysis"), attrs: { value: "analysis" } }),
    ]);
    select.value = simpleDelivery;
    const fields = [
      el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleDelivery" } }, [
        el("span", { text: T("wizardSimpleDelivery") }),
        select,
        el("span", { className: "ac-hint", text: T("wizardSimpleDeliveryHint") }),
      ]),
    ];
    if (simpleDelivery === "code") {
      const currentSession = String(simpleDevelopmentSession || "").trim();
      if (simpleSessionsState.status === "ready" && simpleSessions.length) {
        const sessionSelect = el(
          "select",
          {
            className: "ac-wizard-select",
            id: "wizardSimpleDevelopmentSessionSelect",
            attrs: { "data-wizard-field": "development-session-select" },
          },
          [
            el("option", {
              text: T("wizardSimpleDevelopmentSessionNew"),
              attrs: { value: "" },
            }),
            ...simpleSessions.map((session) =>
              el("option", {
                text: sessionOptionLabel(T, session),
                attrs: {
                  value: session.sessionId,
                  ...(session.state !== "ACTIVE" ? { disabled: "disabled" } : {}),
                },
              })
            ),
          ]
        );
        const selectable = simpleSessions.some(
          (session) => session.sessionId === currentSession && session.state === "ACTIVE"
        );
        sessionSelect.value = selectable ? currentSession : "";
        fields.push(
          el(
            "label",
            {
              className: "ac-wizard-label",
              attrs: { for: "wizardSimpleDevelopmentSessionSelect" },
            },
            [
              el("span", { text: T("wizardSimpleDevelopmentSessionSelect") }),
              sessionSelect,
              el("span", {
                className: "ac-hint",
                attrs: { "data-simple-session-count": String(simpleSessions.length) },
                text: T("wizardSimpleDevelopmentSessionLoaded", {
                  count: simpleSessions.length,
                }),
              }),
            ]
          )
        );
      }
      const sessionInput = el("input", {
        className: "ac-wizard-input",
        id: "wizardSimpleDevelopmentSession",
        attrs: {
          type: "text",
          value: simpleDevelopmentSession,
          autocomplete: "off",
          spellcheck: "false",
          placeholder: T("wizardSimpleDevelopmentSessionPlaceholder"),
        },
      });
      sessionInput.value = simpleDevelopmentSession;
      fields.push(
        el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleDevelopmentSession" } }, [
          el("span", { text: T("wizardSimpleDevelopmentSession") }),
          sessionInput,
          el("span", { className: "ac-hint", text: T("wizardSimpleDevelopmentSessionHint") }),
        ])
      );
    }
    if (simpleDelivery === "analysis") {
      const analysisInput = el("input", {
        className: "ac-wizard-input",
        id: "wizardSimpleAnalysisPath",
        attrs: { type: "text", value: simpleAnalysisPath, autocomplete: "off", spellcheck: "false" },
      });
      analysisInput.value = simpleAnalysisPath;
      fields.push(
        el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleAnalysisPath" } }, [
          el("span", { text: T("wizardSimpleAnalysisPath") }),
          analysisInput,
          el("span", { className: "ac-hint", text: T("wizardSimpleAnalysisPathHint") }),
        ])
      );
    }
    const materials = el("textarea", {
      className: "ac-wizard-textarea",
      id: "wizardSimpleMaterials",
      attrs: {
        rows: "2",
        "aria-label": T("wizardSimpleMaterials"),
        placeholder: T("wizardSimpleMaterialsPlaceholder"),
      },
      text: simpleMaterialText,
    });
    materials.value = simpleMaterialText;
    fields.push(
      el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleMaterials" } }, [
        el("span", { text: T("wizardSimpleMaterials") }),
        materials,
        el("span", { className: "ac-hint", text: T("wizardSimpleMaterialsHint") }),
      ]),
      el("span", {
        className: "ac-hint",
        id: "wizardSimpleMaterialsStatus",
        attrs: { role: "status", "data-tone": simpleMaterialErrors.length ? "error" : undefined },
        text: simpleMaterialStatus,
      })
    );
    return fields;
  }

  function renderSimple() {
    const {
      simpleAuto, simpleDelivery, simpleDevelopmentSession, simpleSessionsState,
      simpleMaterialText, simpleMaterials, simpleMaterialErrors, simpleMaterialStatus,
      simpleAcceptanceAutoNote, deliveryProfileState,
    } = state;
    rebuildPreflight();
    if (deliveryProfileState.status === "idle") {
      void loadDeliveryProfiles().then(() => {
        if (!ui.destroyed && state.simpleMode) render();
      });
    }
    if (
      !simpleReviewReady() &&
      simpleDelivery === "code" &&
      simpleSessionsState.status === "idle"
    ) {
      void loadDevelopmentSessions().then(() => {
        if (!ui.destroyed && state.simpleMode && state.simpleDelivery === "code") render();
      });
    }
    if (simpleReviewReady() && harnessSelected() && nodes.nodesState.status === "idle") {
      void loadNodes({ force: false }).then(() => {
        if (!ui.destroyed && state.simpleMode && simpleReviewReady()) {
          autoSelectSimpleAcceptance();
          render();
        }
      });
    }
    const panel = el("section", {
      className: "ac-wizard-panel",
      id: "wizardSimplePanel",
      attrs: { "data-wizard-panel": "simple", tabindex: "-1" },
    });
    panel.append(
      el("div", { className: "ac-wizard-row" }, [
        el("h2", { className: "ac-wizard-section-title", text: T("wizardSimpleTitle") }),
        el("button", {
          className: "ac-button ac-subtle",
          id: "wizardSwitchAdvanced",
          attrs: { type: "button", "data-action": "wizard-switch-advanced" },
          text: T("wizardSimpleSwitchAdvanced"),
        }),
      ]),
      el("p", { className: "ac-wizard-intro", text: T("wizardSimpleIntro") })
    );
    if (!simpleReviewReady()) {
      const textarea = el("textarea", {
        className: "ac-wizard-textarea",
        id: "wizardRequirement",
        attrs: {
          "data-wizard-field": "requirement",
          "aria-label": T("wizardSimpleRequirementLabel"),
          placeholder: T("wizardRequirementPlaceholder"),
          maxlength: String(REQUIREMENT_MAX_CHARS),
          rows: "7",
        },
        text: store.draft.requirement,
      });
      textarea.value = store.draft.requirement;
      const agentDraftState = readAgentDraft();
      const busy = agentDraftState.inFlight;
      const statusText = busy
        ? T("wizardAgentDraftBusy", { harness: agentDraftState.harness === "claude" ? "Claude" : "Codex" })
        : agentDraftState.error || agentDraftState.message || "";
      panel.append(
        el("label", { className: "ac-wizard-label", attrs: { for: "wizardRequirement" } }, [
          el("span", { text: T("wizardSimpleRequirementLabel") }),
          textarea,
          el("span", { className: "ac-hint", text: T("wizardSimpleRequirementHint") }),
        ]),
        ...simpleDeliveryFields(),
        el("p", { className: "ac-hint", attrs: { "data-simple-agent-hint": "true" }, text: T("wizardSimpleAgentHint") }),
        el("div", { className: "ac-wizard-row" }, [
          el("button", {
            className: "ac-button ac-primary",
            id: "wizardAgentDraftCodex",
            attrs: { type: "button", "data-action": "wizard-agent-draft", "data-harness": "codex", disabled: busy ? "disabled" : undefined },
            text: T("wizardSimpleDraftCodex"),
          }),
          el("button", {
            className: "ac-button",
            id: "wizardAgentDraftClaude",
            attrs: { type: "button", "data-action": "wizard-agent-draft", "data-harness": "claude", disabled: busy ? "disabled" : undefined },
            text: T("wizardSimpleDraftClaude"),
          }),
        ]),
        el("span", {
          className: "ac-wizard-status",
          id: "wizardAgentDraftStatus",
          attrs: { role: "status", "aria-live": "polite", tabindex: "-1", "data-tone": agentDraftState.error ? "error" : undefined },
          text: statusText,
        }),
        ...(simpleErrorBlock() ? [simpleErrorBlock()] : []),
        el("div", { className: "ac-wizard-actions" }, [
          el("button", { className: "ac-button ac-subtle", attrs: { type: "button", "data-action": "wizard-cancel" }, text: T("wizardCancel") }),
        ])
      );
      return panel;
    }
    // Review: only the user-relevant things — what will change, what will
    // not, the editable acceptance criteria and the assumptions.
    const instruction = store.draft.goal.instructionRef || store.draft.requirement;
    const allow = (store.draft.goal.allow || []).map((c) => String(c.objectRef || "").replace(/^path:/, "")).filter(Boolean);
    const deny = (store.draft.goal.deny || []).map((c) => String(c.objectRef || "").replace(/^path:/, "")).filter(Boolean);
    const pathList = (items) =>
      items.length
        ? el("ul", { className: "ac-preflight-list" }, items.map((item) => el("li", { className: "ac-preflight-item", text: item })))
        : null;
    const section = el("section", { className: "ac-wizard-section", id: "wizardSimpleReview" }, [
      el("h3", { className: "ac-wizard-section-title", text: T("wizardSimpleReviewTitle") }),
      el("p", { className: "ac-wizard-intro", text: T("wizardSimpleReviewIntro") }),
    ]);
    const targetProject = String((store.draft && store.draft.projectId) || "").trim();
    const selectedNode = typeof selectedNodeView === "function" ? selectedNodeView() : null;
    const targetNode = selectedNode ? selectedNode.nodeId : "";
    const nodeHost = selectedNode && selectedNode.node && selectedNode.node.host
      ? selectedNode.node.host
      : null;
    const targetHost = nodeHost
      ? [nodeHost.hostLabel, nodeHost.sourceLabel].filter(Boolean).join(" · ")
      : "";
    section.append(
      el("div", {
        className: "ac-simple-target",
        id: "wizardSimpleTarget",
        attrs: {
          "data-simple-target": "true",
          "data-simple-target-project": targetProject,
          "data-simple-target-node": targetNode,
          "data-simple-target-host": targetHost,
        },
      }, [
        el("h4", { text: T("wizardSimpleTargetTitle") }),
        el("dl", { className: "ac-simple-target-list" }, [
          el("dt", { text: T("wizardSimpleTargetProject") }),
          el("dd", { text: targetProject || T("wizardSimpleTargetProjectMissing") }),
          el("dt", { text: T("wizardSimpleTargetNode") }),
          el("dd", { text: targetNode || T("wizardSimpleTargetNodePending") }),
          el("dt", { text: T("wizardSimpleTargetHost") }),
          el("dd", { text: targetHost || "—" }),
        ]),
      ]),
      el("h4", { text: T("wizardSimpleWhat") }),
      el("p", { text: instruction }),
      el("h4", { text: T("wizardSimpleAllow") }),
      pathList(allow) || el("p", { className: "ac-hint", text: "—" }),
    );
    if (!allow.length) {
      section.append(
        el("div", {
          className: "ac-inline-note",
          attrs: { "data-tone": "error", "data-simple-no-allow": "true" },
          text: T("wizardSimpleNoAllow"),
        })
      );
    }
    section.append(
      el("h4", { text: T("wizardSimpleDeny") }),
      deny.length ? pathList(deny) : el("p", { className: "ac-hint", text: T("wizardSimpleNoDeny") })
    );
    if (simpleDelivery === "analysis") {
      section.append(
        el("p", {
          className: "ac-inline-note",
          attrs: { "data-simple-analysis": "true" },
          text: T("wizardSimpleAnalysisReview", {
            path: simpleAnalysisOutputPath() || analysisDefaultPath(),
          }),
        })
      );
    }
    if (simpleDelivery === "code" && String(simpleDevelopmentSession || "").trim()) {
      section.append(
        el("p", {
          className: "ac-inline-note",
          attrs: { "data-simple-session": "true" },
          text: T("wizardSimpleDevelopmentSessionReview", {
            session: String(simpleDevelopmentSession).trim(),
          }),
        })
      );
    }
    if (simpleMaterials.length) {
      section.append(
        el("details", { className: "ac-wizard-json", id: "wizardSimpleMaterialsResolved" }, [
          el("summary", { text: T("wizardSimpleMaterialsResolvedTitle", { count: simpleMaterials.length }) }),
          el("ul", { className: "ac-preflight-list" }, simpleMaterials.map((item) =>
            el("li", {
              className: "ac-preflight-item",
              text: `${item.id} — ${item.title || item.source} (${item.source})`,
            })
          )),
        ])
      );
    }
    const catalog = simpleAcceptanceCatalog();
    const selectedRefs = simpleAcceptanceValue()
      .split(/[,，;；\s]+/)
      .map((item) => item.trim().toUpperCase())
      .filter(Boolean);
    const catalogIds = new Set(catalog.map((check) => check.acceptanceId));
    const acceptanceFacts = simpleAcceptanceFacts();
    const matchingChecks = acceptanceFacts.matching;
    let simpleAcceptanceBlocked = false;
    if (catalog.length) {
      section.append(
        el("h4", { text: T("wizardSimpleAcceptanceChecks") }),
        el("p", { className: "ac-hint", text: T("wizardSimpleAcceptanceChecksHint") }),
        el("div", {
          className: "ac-wizard-row",
          id: "wizardSimpleAcceptanceChoices",
          attrs: { "data-simple-acceptance-catalog": "true" },
        }, catalog.map((check) => {
          const boxId = `wizardSimpleAcceptanceChoice-${check.acceptanceId}`;
          return el("label", { className: "ac-confirm-box", attrs: { for: boxId, "data-simple-acceptance-card": check.acceptanceId } }, [
            el("input", {
              attrs: {
                type: "checkbox",
                id: boxId,
                "data-simple-acceptance-choice": check.acceptanceId,
                checked: selectedRefs.includes(check.acceptanceId) ? "checked" : undefined,
              },
            }),
            el("span", {}, [
              el("strong", { text: check.acceptanceId }),
              el("span", { text: ` — ${check.summary || "—"}` }),
            ]),
          ]);
        }))
      );
      const unknown = selectedRefs.filter((ref) => !catalogIds.has(ref));
      if (unknown.length) {
        section.append(
          el("div", {
            className: "ac-inline-note",
            attrs: { "data-tone": "warning", "data-simple-acceptance-unknown": "true" },
            text: T("wizardSimpleAcceptanceUnknown", { ids: unknown.join(", ") }),
          })
        );
      }
      const mismatched = catalog
        .filter((check) => selectedRefs.includes(check.acceptanceId) && check.paths.length)
        .flatMap((check) => check.paths.filter((p) => !simplePathMatchesAllow(p, allow)).map((p) => `${check.acceptanceId}:${p}`));
      if (mismatched.length) {
        const mismatchIds = Array.from(new Set(mismatched.map((x) => x.split(":")[0])));
        const mismatchPaths = Array.from(new Set(mismatched.map((x) => x.slice(x.indexOf(":") + 1))));
        section.append(
          el("div", {
            className: "ac-inline-note",
            attrs: { "data-tone": "warning", "data-simple-acceptance-mismatch": "true" },
            text: T("wizardSimpleAcceptanceMismatch", { ids: mismatchIds.join(", "), paths: mismatchPaths.join(", ") }),
          })
        );
      }
      if (simpleAcceptanceAutoNote) {
        section.append(
          el("p", { className: "ac-hint", attrs: { "data-simple-acceptance-auto": "true" }, text: simpleAcceptanceAutoNote })
        );
      }
      const blockedMessage = mismatched.length
        ? T("wizardSimpleAcceptanceMismatchBlocked")
        : unknown.length
          ? T("wizardSimpleAcceptanceUnknown", { ids: unknown.join(", ") })
          : !selectedRefs.length
            ? T("wizardSimpleAcceptanceNoSelection")
            : "";
      if (blockedMessage) {
        simpleAcceptanceBlocked = true;
        section.append(
          el("div", {
            className: "ac-inline-note",
            attrs: { "data-tone": "error", "data-simple-acceptance-blocked": "true" },
          }, [
            el("p", { text: blockedMessage }),
            matchingChecks.length
              ? el("button", {
                  className: "ac-button",
                  id: "wizardSimpleAcceptanceUseMatching",
                  attrs: {
                    type: "button",
                    "data-action": "wizard-simple-acceptance-use-matching",
                    "data-simple-acceptance-matching-ids": matchingChecks
                      .map((check) => check.acceptanceId)
                      .join(", "),
                  },
                  text: T("wizardSimpleAcceptanceUseMatching", {
                    ids: matchingChecks.map((check) => check.acceptanceId).join(", "),
                  }),
                })
              : null,
          ].filter(Boolean))
        );
      }
    }
    const acceptanceInput = el("input", {
      className: "ac-wizard-input",
      id: "wizardSimpleAcceptance",
      attrs: { type: "text", value: simpleAcceptanceValue(), autocomplete: "off", spellcheck: "false" },
    });
    acceptanceInput.value = simpleAcceptanceValue();
    const acceptanceField = el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleAcceptance" } }, [
      el("span", { text: T("wizardSimpleAcceptance") }),
      acceptanceInput,
      el("span", { className: "ac-hint", text: T("wizardSimpleAcceptanceHint") }),
    ]);
    if (catalog.length) {
      section.append(
        el("details", { className: "ac-wizard-json", id: "wizardSimpleAcceptanceManual" }, [
          el("summary", { text: T("wizardSimpleAcceptanceManual") }),
          acceptanceField,
        ])
      );
    } else {
      section.append(acceptanceField);
    }
    section.append(
      el("details", { className: "ac-wizard-json", id: "wizardSimpleAcceptanceHelp" }, [
        el("summary", { text: T("wizardSimpleAcceptanceHelpTitle") }),
        el("p", { className: "ac-hint", text: T("wizardSimpleAcceptanceHelp") }),
      ])
    );
    const assumptionsBlock = agentAssumptionsBlock();
    if (assumptionsBlock) section.append(assumptionsBlock);
    if (!checks.preflightResult.ok) {
      section.append(
        el("div", {
          className: "ac-inline-note",
          attrs: { "data-tone": "error", "data-simple-preflight": "blocked" },
          text: T("wizardSimplePreflightBlocked"),
        })
      );
    }
    section.append(
      el("label", { className: "ac-confirm-box", attrs: { for: "wizardSimpleAuto" } }, [
        el("input", {
          attrs: { type: "checkbox", id: "wizardSimpleAuto", checked: simpleAuto ? "checked" : undefined },
        }),
        el("span", {}, [
          el("strong", { text: T("wizardSimpleAuto") }),
          el("span", { className: "ac-hint", text: ` ${T("wizardSimpleAutoHint")}` }),
        ]),
      ]),
      ...(simpleErrorBlock() ? [simpleErrorBlock()] : []),
      el("div", { className: "ac-wizard-actions" }, [
        el("button", {
          className: "ac-button",
          id: "wizardSimpleEdit",
          attrs: { type: "button", "data-action": "wizard-simple-edit" },
          text: T("wizardSimpleEdit"),
        }),
        el("button", {
          className: "ac-button ac-primary",
          id: "wizardSimpleRun",
          attrs: {
            type: "button",
            "data-action": "wizard-simple-run",
            disabled: createState.submitting || !checks.preflightResult.ok || !allow.length || simpleAcceptanceBlocked ? "disabled" : undefined,
          },
          text: createState.submitting ? T("wizardCreating") : T("wizardSimpleStart"),
        }),
      ])
    );
    panel.append(section);
    return panel;
  }

  return { renderSimple };
}
