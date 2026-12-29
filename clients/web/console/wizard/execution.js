import { el } from "../core/dom.js";
import { badge } from "./text.js";
import { formatTime } from "../core/format.js";
import { scenarioPolicy, clampRequiredApprovals } from "../core/goal.js";

// Advanced step 3. Choose an execution environment and approval policy.
export function createExecutionStep({ ui, store, nodes, fields }) {
  const { T } = ui;
  const { currentPack } = store;
  const {
    harnessValue, harnessOptions, harnessSelected, harnessGuidanceText, nodeView,
    nodeSelectionReady, nodeNoneError,
  } = nodes;
  const { stepErrorBlock } = fields;

  function nodeCard(view) {
    const { draft } = store;
    const node = view.node;
    const capability =
      node.capabilityRef ||
      (Array.isArray(node.capabilities) ? node.capabilities.join(", ") : "") ||
      "—";
    const actions = Array.isArray(node.availableActions)
      ? node.availableActions.join(", ")
      : "—";
    const card = el("article", {
      className: "ac-node-card",
      attrs: {
        "data-node-id": view.nodeId,
        "data-node-choice": view.nodeId,
        "data-node-online": view.online ? "true" : "false",
        "data-node-compatible": view.compatible ? "true" : "false",
        "data-node-disabled": view.disabled ? "true" : "false",
        "data-node-selected": draft.selectedNodeId === view.nodeId ? "true" : "false",
        "data-node-recommended": view.recommended ? "true" : "false",
      },
    });
    const head = el("div", { className: "ac-node-head" }, [
      el("span", { className: "ac-node-name", text: view.nodeId }),
      badge(
        view.online ? T("wizardNodeOnline") : T("wizardNodeOffline"),
        view.online ? "done" : "idle"
      ),
      badge(
        view.compatible ? T("wizardNodeCompatible") : T("wizardNodeIncompatible"),
        view.compatible ? "done" : "blocked"
      ),
      view.recommended ? badge(T("wizardNodeRecommended"), "running") : null,
      draft.selectedNodeId === view.nodeId ? badge(T("wizardNodeSelected"), "waiting") : null,
    ].filter(Boolean));
    const details = el("div", { className: "ac-node-details" }, [
      el("span", { text: T("wizardNodeHarness", { harness: view.harness || "—" }) }),
      el("span", { text: T("wizardNodeCapability", { capability: String(capability) }) }),
      el("span", { text: T("wizardNodeLastSeen", { time: formatTime(node.lastSeen) || T("timeUnknown") }) }),
      el("span", { text: T("wizardNodeActions", { actions: String(actions) }) }),
      node.host
        ? el("span", {
            attrs: {
              "data-node-host": String(node.host.hostLabel || ""),
              "data-node-source": String(node.host.sourceLabel || ""),
            },
            text: T("wizardNodeHost", {
              host: String(node.host.hostLabel || "—"),
              source: String(node.host.sourceLabel || "—"),
            }),
          })
        : null,
    ]);
    const main = el("div", { className: "ac-node-main" }, [head, details]);
    if (!node.online || !view.compatible) {
      const reasons = el("div", {
        className: "ac-node-reasons",
        attrs: { "data-node-reason": "true", "data-tone": view.online ? "blocked" : "blocked" },
        text: view.reasons.join(" · "),
      });
      main.append(reasons);
    }
    const button = el("button", {
      className: `ac-button${draft.selectedNodeId === view.nodeId ? "" : " ac-primary"}`,
      attrs: {
        type: "button",
        "data-action": "wizard-select-node",
        "data-node-choice": view.nodeId,
        "aria-pressed": draft.selectedNodeId === view.nodeId ? "true" : "false",
        disabled: view.disabled ? "disabled" : undefined,
      },
      text:
        draft.selectedNodeId === view.nodeId
          ? T("wizardNodeSelected")
          : T("wizardNodeSelect"),
    });
    card.append(main, button);
    return card;
  }

  function policyBox() {
    const { draft } = store;
    const pack = currentPack();
    const box = el("section", {
      className: "ac-policy-box",
      id: "wizardPolicyBox",
      attrs: {
        "data-wizard-policy": "true",
        "data-policy-source": pack ? "scenario" : draft.customMakerChecker ? "custom" : "standard",
      },
    });
    box.append(
      el("h3", { className: "ac-wizard-section-title", text: T("wizardPolicyTitle") })
    );
    if (pack) {
      const policy = scenarioPolicy(pack);
      box.append(
        el("p", {
          className: "ac-inline-note",
          attrs: { "data-tone": "info", "data-policy-readonly": "true" },
          text: T("wizardPolicyScenario", {
            maker: policy.makerChecker ? T("wizardScenarioOn") : T("wizardScenarioOff"),
            required: policy.requiredApprovals,
          }),
        }),
        el("p", {
          className: "ac-clause-detail",
          text: `${pack.name || pack.id} (${pack.id}@${pack.version || "?"})`,
        }),
        el("p", { className: "ac-hint", text: T("wizardScenarioHint") })
      );
      return box;
    }
    box.append(
      el("p", { className: "ac-clause-detail", text: T("wizardPolicyCustom") })
    );
    const makerLabel = el("label", { className: "ac-confirm-box", attrs: { for: "wizardMakerChecker" } }, [
      el("input", {
        attrs: {
          type: "checkbox",
          id: "wizardMakerChecker",
          "data-wizard-field": "maker-checker",
          checked: draft.customMakerChecker ? "checked" : undefined,
        },
      }),
      el("span", {}, [
        el("strong", { text: T("wizardMakerChecker") }),
        el("span", { className: "ac-hint", text: ` ${T("wizardMakerCheckerHint")}` }),
      ]),
    ]);
    box.append(makerLabel);
    if (draft.customMakerChecker) {
      const select = el(
        "select",
        {
          className: "ac-wizard-select",
          id: "wizardRequiredApprovals",
          attrs: { "data-wizard-field": "required-approvals", "aria-label": T("wizardRequiredApprovals") },
        },
        [1, 2, 3, 4, 5].map((count) =>
          el("option", {
            attrs: {
              value: String(count),
              selected: clampRequiredApprovals(store.draft.requiredApprovals) === count ? "selected" : undefined,
            },
            text: T("wizardRequiredApprovalsOption", { count }),
          })
        )
      );
      box.append(
        el("label", { className: "ac-wizard-label", attrs: { for: "wizardRequiredApprovals" } }, [
          el("span", { text: T("wizardRequiredApprovals") }),
          select,
        ]),
        el("p", {
          className: "ac-clause-detail",
          text:
            clampRequiredApprovals(draft.requiredApprovals) > 1
              ? T("wizardQuorumMany", { count: clampRequiredApprovals(draft.requiredApprovals) })
              : T("wizardQuorumOne"),
        }),
        el("p", { className: "ac-clause-detail", text: T("wizardPolicyVeto") })
      );
    } else {
      box.append(
        el("p", { className: "ac-clause-detail", text: T("wizardPolicyStandard") }),
        el("p", { className: "ac-clause-detail", text: T("wizardPolicyVeto") })
      );
    }
    return box;
  }

  function renderStep3() {
    const { nodesState } = nodes;
    const { draft } = store;
    const panel = el("section", {
      className: "ac-wizard-panel",
      id: "wizardPanel3",
      attrs: { "data-wizard-panel": "3", tabindex: "-1" },
    });
    panel.append(
      el("h2", {
        className: "ac-wizard-section-title",
        id: "wizardStepHeading3",
        attrs: { tabindex: "-1" },
        text: T("wizardStep3Title"),
      }),
      el("p", { className: "ac-wizard-intro", text: T("wizardStep3Subtitle") })
    );
    // Explicit harness selection: harness lives here (not under Advanced);
    // no node fetch/auto-select occurs until the user picks one.
    const currentHarness = harnessValue();
    const harnessSection = el("section", {
      className: "ac-wizard-section",
      id: "wizardHarnessSection",
      attrs: { "data-wizard-harness": "true", "data-harness-selected": currentHarness || "" },
    });
    harnessSection.append(
      el("h3", { className: "ac-wizard-section-title", text: T("wizardHarnessTitle") }),
      el("p", { className: "ac-hint", id: "wizardHarnessHint", text: T("wizardHarnessHint") }),
      el("div", {
        className: "ac-harness-grid",
        attrs: { role: "radiogroup", "aria-label": T("wizardHarnessSelectAria") },
      }, harnessOptions().map((option) => el("label", {
        className: `ac-harness-option${option.selected ? " is-selected" : ""}`,
        attrs: {
          for: option.id,
          "data-harness-option": option.value,
          "data-harness-selected": option.selected ? "true" : "false",
        },
      }, [
        el("input", {
          attrs: {
            type: "radio",
            name: "wizardHarness",
            id: option.id,
            value: option.value,
            "data-harness-radio": "true",
            "data-execution-field": "harness",
            "aria-describedby": `${option.id}Hint`,
            checked: option.selected ? "checked" : undefined,
          },
        }),
        el("span", { className: "ac-harness-option-body" }, [
          el("strong", { text: option.label || T(option.labelKey) }),
          el("span", { className: "ac-hint", id: `${option.id}Hint`, text: T(option.hintKey) }),
          option.selected
            ? el("span", { className: "ac-harness-selected-badge", text: T("wizardHarnessSelected", { harness: option.value }) })
            : null,
        ].filter(Boolean)),
      ]))),
      el("p", { className: "ac-hint", id: "wizardHarnessChangeHint", text: T("wizardHarnessChangeHint") })
    );
    const nodeSection = el("section", {
      className: "ac-wizard-section",
      id: "wizardNodes",
      attrs: { "data-wizard-nodes": "true" },
    });
    nodeSection.append(
      el("h3", { className: "ac-wizard-section-title", text: T("wizardNodesTitle") }),
      el("p", { className: "ac-hint", text: T("wizardNodesHint") })
    );
    if (!harnessSelected()) {
      nodeSection.append(
        el("p", {
          className: "ac-inline-note",
          id: "wizardHarnessRequired",
          attrs: { "data-tone": "info", "data-harness-required": "true" },
          text: T("wizardHarnessRequired"),
        })
      );
    } else if (nodesState.status === "loading" && !nodesState.items.length) {
      nodeSection.append(
        el("p", { className: "ac-inline-note", attrs: { "data-tone": "info" }, text: T("wizardNodesLoading") }),
        el("div", { className: "ac-wizard-row-start" }, [
          el("button", {
            className: "ac-button",
            attrs: { type: "button", "data-action": "wizard-retry-nodes" },
            text: T("wizardNodesRetry"),
          }),
        ])
      );
    } else if (nodesState.status === "error") {
      nodeSection.append(
        el("div", { className: "ac-wizard-error", attrs: { role: "alert" } }, [
          el("span", {
            text: `${T("wizardNodesError")} ${nodesState.error || ""}`,
          }),
          el("button", {
            className: "ac-button",
            attrs: { type: "button", "data-action": "wizard-retry-nodes" },
            text: T("wizardNodesRetry"),
          }),
        ])
      );
    } else if (nodesState.status === "ok" && !nodesState.items.length) {
      nodeSection.append(
        el("p", { className: "ac-inline-note", attrs: { "data-tone": "warning" }, text: T("wizardNodesEmpty") }),
        el("p", {
          className: "ac-inline-note",
          id: "wizardNodeNoneGuidance",
          attrs: { "data-tone": "info", "data-harness-guidance": "true" },
          text: harnessGuidanceText(),
        })
      );
    } else if (nodesState.status === "ok") {
      const views = nodesState.items.map(nodeView);
      const onlineCompatible = views.filter((view) => !view.disabled);
      nodeSection.append(
        el("p", {
          className: "ac-clause-detail",
          id: "wizardNodeStatus",
          attrs: {
            "data-node-status": "true",
            "data-online-compatible": String(onlineCompatible.length),
          },
          text: `${T("wizardNodesTitle")}: ${onlineCompatible.length}/${views.length} ${T("wizardNodeCompatible")}`,
        }),
        el("div", { className: "ac-node-grid" }, views.map(nodeCard))
      );
      if (!onlineCompatible.length) {
        nodeSection.append(
          el("p", {
            className: "ac-inline-note",
            id: "wizardNodeNone",
            attrs: { "data-tone": "error", "data-node-blocked": "true" },
            text: `${T("wizardNodeNoneBlocked")} ${T("wizardNodeNoneHarnessReason", { harness: harnessValue(), mode: (draft.execution && draft.execution.mode) || "—" })}`,
          }),
          el("p", {
            className: "ac-inline-note ac-harness-runner-hint",
            id: "wizardNodeNoneGuidance",
            attrs: { "data-tone": "info", "data-harness-guidance": "true" },
            text: harnessGuidanceText(),
          })
        );
      }
    } else {
      nodeSection.append(
        el("div", { className: "ac-wizard-row-start" }, [
          el("button", {
            className: "ac-button",
            attrs: { type: "button", "data-action": "wizard-retry-nodes" },
            text: T("wizardNodesRetry"),
          }),
        ])
      );
    }
    const execution = draft.execution || {};
    const advanced = el("details", {
      className: "ac-wizard-json",
      id: "wizardAdvancedExecution",
      attrs: {
        "data-wizard-advanced-execution": "true",
        open: ui.advancedExecutionOpen ? "" : undefined,
      },
    });
    const advInput = (id, field, label) =>
      el("label", { className: "ac-wizard-label", attrs: { for: id } }, [
        el("span", { text: label }),
        el("input", {
          className: "ac-wizard-input",
          id,
          attrs: {
            type: "text",
            value: execution[field] || "",
            "data-execution-field": field,
            autocomplete: "off",
            spellcheck: "false",
          },
        }),
      ]);
    advanced.append(
      el("summary", { text: T("wizardExecutionAdvancedTitle") }),
      el("div", { className: "ac-wizard-json-body" }, [
        el("p", { className: "ac-hint", text: T("wizardExecutionAdvancedHint") }),
        advInput("wizardMode", "mode", T("wizardMode")),
        advInput("wizardCapability", "capabilityRef", T("wizardCapability")),
        advInput("wizardSop", "sopRef", T("wizardSopRef")),
      ])
    );
    const nextBlocked = !harnessSelected()
      ? T("wizardHarnessRequired")
      : !nodeSelectionReady()
        ? nodeNoneError()
        : "";
    const nextDisabled = !harnessSelected() || !nodeSelectionReady();
    panel.append(
      harnessSection,
      nodeSection,
      policyBox(),
      advanced,
      stepErrorBlock(),
      el("p", {
        className: "ac-inline-note",
        id: "wizardNextBlocked",
        attrs: { "data-tone": "info", "data-next-blocked": nextBlocked ? "true" : "false", hidden: !nextBlocked ? "" : undefined },
        text: nextBlocked,
      }),
      el("div", { className: "ac-wizard-actions" }, [
        el("button", {
          className: "ac-button ac-subtle",
          id: "wizardBack3",
          attrs: { type: "button", "data-action": "wizard-back" },
          text: T("wizardBack"),
        }),
        el("div", { className: "ac-wizard-actions-primary" }, [
          el("button", {
            className: "ac-button ac-primary",
            id: "wizardNext3",
            attrs: {
              type: "button",
              "data-action": "wizard-next",
              "aria-disabled": nextDisabled ? "true" : "false",
              disabled: nextDisabled ? "disabled" : undefined,
            },
            text: T("wizardNext"),
          }),
        ]),
      ])
    );
    return panel;
  }

  return { renderStep3 };
}
