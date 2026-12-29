/*
 * Simple-mode wizard DOM view: requirement/agent-draft step, delivery,
 * development-session and material fields, and the review panel with editable
 * acceptance choices. Pure rendering over the controller state exposed by
 * `createSimpleMode`; no network, storage or state mutation of its own.
 */

import { el } from "../../core/dom.js";
import { requirementReview } from "../../core/requirement-review.js";
import { MAX_TEXT, REQUIREMENT_MAX_CHARS } from "../../core/goal.js";
import { scenarioPolicy } from "../../core/goal/scenarios.js";
import { suggestedCodeFile } from "./acceptance.js";
import { sessionOptionLabels } from "./sessions.js";

function toolName(value) {
  return value === "opencode" ? "OpenCode" : value === "dsh" ? "DeepSeek Harness"
    : value === "codex" ? "Codex" : value === "claude" ? "Claude" : value;
}

export function createSimpleView({
  ui, store, nodes, fields, checks, createState, readAgentDraft, state, api,
}) {
  const { T, render } = ui;
  const { harnessSelected, loadNodes, selectedNodeView } = nodes;
  const { agentAssumptionsBlock } = fields;
  const { rebuildPreflight } = checks;
  const {
    simpleReviewReady,
    simpleAcceptanceFacts, deliveryCovered, autoSelectSimpleAcceptance, loadDeliveryProfiles,
    loadDevelopmentSessions, analysisDefaultPath, simpleAnalysisOutputPath,
  } = api;

  function simpleErrorBlock() {
    const { simpleError } = state;
    const error = simpleError || createState.error || ui.stepError;
    const message = state.codePlan && /\b(CODEUNIT|AC\d+|W[01])\b/.test(error)
      ? T("wizardCodeChanged") : error;
    if (!message) return null;
    return el("div", { className: "ac-wizard-error", attrs: { role: "alert", "data-simple-create-error": "true" } }, [
      el("span", { text: message }),
    ]);
  }

  function simpleDeliveryFields() {
    const {
      simpleDelivery, codeMode, codeScope, codeStarterOnly, codeTestsAvailable,
      generalCodeAvailable, codeScopeText,
      simpleAnalysisPath, simpleMaterialText, simpleMaterialErrors, simpleMaterialStatus,
    } = state;
    const fields = [];
    if (codeStarterOnly && simpleDelivery === "code") {
      fields.push(el("p", { className: "ac-hint", text: T("wizardCodeStarter", codeScope) }));
    } else {
      const select = el("select", {
        className: "ac-wizard-select", id: "wizardSimpleDelivery",
        attrs: { "data-wizard-field": "delivery" },
      }, [
        el("option", {
          text: T("wizardSimpleDeliveryCode"),
          attrs: {
            value: "code",
            disabled: state.documentStarter ? "disabled" : undefined,
          },
        }),
        el("option", {
          text: T("wizardSimpleDeliveryAnalysis"),
          attrs: { value: "analysis", disabled: codeStarterOnly ? "disabled" : undefined },
        }),
      ]);
      select.value = simpleDelivery;
      fields.push(el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleDelivery" } }, [
        el("span", { text: T("wizardSimpleDelivery") }),
        select,
        el("span", { className: "ac-hint",
          text: simpleDelivery === "analysis"
            ? T(state.documentStarter ? "wizardDocumentStarter" : "wizardSimpleDeliveryHint")
            : T(codeMode === "tests" ? "wizardCodeStarter" : "wizardSimpleDeliveryHint", codeScope) }),
      ]));
    }
    if (simpleDelivery === "code" && codeTestsAvailable && generalCodeAvailable) {
      const codeModeSelect = el("select", {
        className: "ac-wizard-select", id: "wizardSimpleCodeMode",
        attrs: { "data-wizard-field": "codeMode" },
      }, [
        el("option", { text: T("wizardCodeModeTests"), attrs: { value: "tests" } }),
        el("option", { text: T("wizardCodeModeAgent"), attrs: { value: "agent" } }),
      ]);
      codeModeSelect.value = codeMode;
      fields.push(el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleCodeMode" } }, [
        el("span", { text: T("wizardCodeMode") }),
        codeModeSelect,
        el("span", { className: "ac-hint", text: T("wizardCodeModeHint") }),
      ]));
    }
    if (simpleDelivery === "code" && codeMode === "agent") {
      const scopeInput = el("input", {
        className: "ac-wizard-input",
        id: "wizardSimpleCodeScope",
        value: codeScopeText,
        attrs: {
          type: "text",
          autocomplete: "off",
          spellcheck: "false",
          placeholder: T("wizardLocalPlanPathsPlaceholder"),
        },
      });
      scopeInput.value = codeScopeText;
      fields.push(el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleCodeScope" } }, [
        el("span", { text: T("wizardLocalPlanPaths") }),
        scopeInput,
        el("span", { className: "ac-hint", text: T("wizardLocalPlanPathsHint") }),
      ]));
    }
    if (simpleDelivery === "code" && state.sessions.id) {
      fields.push(el("p", { className: "ac-hint",
        text: T(codeMode === "tests" ? "wizardCodeSession" : "wizardSessionPending") }),
        el("button", { className: "ac-button", text: T("wizardSimpleDevelopmentSessionNew"),
          attrs: { type: "button", "data-action": "wizard-reset-session" } }));
    }
    if (simpleDelivery === "code" && codeMode === "tests") {
      fields.push(el("label", { className: "ac-wizard-label", attrs: { for: "wizardSimpleCodePath" } }, [
        el("span", { text: T("wizardCodePath") }),
        el("input", {
          className: "ac-wizard-input", id: "wizardSimpleCodePath", value: state.simpleCodePath,
          attrs: { type: "text", maxlength: String(MAX_TEXT - 5), autocomplete: "off", spellcheck: "false" },
        }),
        el("span", { className: "ac-hint", text: T("wizardCodePathHint", codeScope) }),
      ]));
      const path = suggestedCodeFile(store.draft.requirement, state.simpleCodePath, codeScope.source);
      fields.push(el("button", {
        className: "ac-button", id: "wizardUseCodeFile", text: path ? T("wizardUseCodeFile", { path }) : "",
        attrs: { type: "button", "data-action": "wizard-use-code-file", hidden: !path },
      }));
    } else if (simpleDelivery === "analysis") {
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
    fields.push(el("details", {
      className: "ac-wizard-json",
      id: "wizardSimpleOptions",
      attrs: { open: simpleMaterialText || simpleMaterialStatus ? "open" : undefined },
    }, [
      el("summary", { text: T("wizardSimpleOptions") }),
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
    ]));
    return fields;
  }

  function sessionFields() {
    const { sessions } = state;
    const { status, items, hasMore, lookupError } = sessions.list;
    const selected = sessions.selected;
    const group = el("div", { className: "ac-wizard-section", id: "wizardSimpleDevelopmentSession" });
    const disabled = createState.submitting || state.refreshing || status === "loading";
    if (items.length || sessions.id) {
      const labels = sessionOptionLabels(T, items);
      const picker = el("select", {
        className: "ac-wizard-select", id: "wizardSimpleDevelopmentSessionSelect",
        attrs: { disabled: disabled ? "disabled" : undefined },
      }, [
        ...(sessions.blocked ? [el("option", {
          text: T("wizardSessionChoose"), attrs: { value: "!", disabled: "disabled" },
        })] : []),
        el("option", { text: T("wizardSimpleDevelopmentSessionNew"), attrs: { value: "" } }),
        ...items.map((item, i) => el("option", {
          text: labels[i],
          attrs: { value: item.sessionId, disabled: item.blocked ? "disabled" : undefined },
        })),
      ]);
      picker.value = sessions.blocked ? "!" : sessions.id;
      group.append(el("label", { className: "ac-wizard-label",
        attrs: { for: "wizardSimpleDevelopmentSessionSelect" },
      }, [el("span", { text: T("wizardSimpleDevelopmentSessionSelect") }), picker]));
    }
    const info = status === "loading" ? "wizardSessionLoading" :
      status === "error" ? "wizardSessionError" :
      status === "unavailable" ? "wizardSessionUnsupported" :
      items.length ? "wizardSimpleDevelopmentSessionHint" : "wizardSessionEmpty";
    group.append(el("p", { className: "ac-hint", attrs: { role: "status" },
      text: T(selected ? "wizardSessionSelected" : info) }));
    if (selected) {
      const { latestTaskId, headCommit, baseCommit } = selected.version;
      const query = new URLSearchParams({ project: store.draft.projectId, task: latestTaskId, tab: "overview" });
      group.append(
        el("a", { text: T("wizardSessionPrevious"), attrs: {
          href: "?" + query, target: "_blank", rel: "noopener noreferrer", "data-previous-task": "true",
        } }),
        el("details", { className: "ac-wizard-json", id: "wizardSessionDetails" }, [
          el("summary", { text: T("wizardSessionDetails") }),
          el("p", { className: "ac-hint", attrs: { "data-simple-session": selected.sessionId },
            text: T("wizardSimpleDevelopmentSessionReview", {
              session: selected.branch, node: store.draft.selectedNodeId, task: latestTaskId,
              head: headCommit.slice(0, 12), base: baseCommit.slice(0, 12),
            }) }),
        ]),
      );
    }
    if (sessions.blocked && status !== "loading" && !createState.error) {
      group.append(el("p", { className: "ac-inline-note", attrs: { role: "alert" },
        text: T(lookupError ? "wizardSessionMissing" : "wizardSessionReselect") }));
    }
    if (hasMore) {
      group.append(el("details", { className: "ac-wizard-json" }, [
        el("summary", { text: T("wizardSessionOlder") }),
        el("input", { className: "ac-wizard-input", id: "wizardSessionLookup", attrs: {
          type: "text", maxlength: "64", autocomplete: "off", "aria-label": T("wizardSessionOlder"),
        } }),
        el("button", { className: "ac-button", text: T("wizardSessionLookup"),
          attrs: { type: "button", "data-action": "wizard-lookup-session", disabled: disabled ? "disabled" : undefined } }),
      ]));
    }
    if (status === "ready" || status === "error") {
      group.append(el("button", { className: "ac-button ac-subtle", text: T("wizardSessionRefresh"),
        attrs: { type: "button", "data-action": "wizard-refresh-sessions", disabled: disabled ? "disabled" : undefined } }));
    }
    return group;
  }

  function renderSimple() {
    const {
      simpleAuto, simpleAutoAcceptFinal, simpleDelivery, sessions, codeMode, codeTestsMode, codePlan,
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
      simpleReviewReady() && nodes.nodeSelectionReady() &&
      simpleDelivery === "code" && !codePlan && sessions.list.status === "idle"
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
    const reviewingCode = codePlan && simpleReviewReady();
    const panel = el("section", {
      className: "ac-wizard-panel",
      id: "wizardSimplePanel",
      attrs: { "data-wizard-panel": "simple", "data-code-starter": codeTestsMode || reviewingCode, tabindex: "-1" },
    });
    panel.append(
      el("div", { className: "ac-wizard-row" }, [
        el("h2", { className: "ac-wizard-section-title", text: T(reviewingCode ? "wizardSimpleReviewTitle" : "wizardSimpleTitle") }),
        el("button", {
          className: "ac-button ac-subtle",
          id: "wizardSwitchAdvanced",
          attrs: { type: "button", "data-action": "wizard-switch-advanced" },
          text: T("wizardSimpleSwitchAdvanced"),
        }),
      ]),
      el("p", { className: "ac-wizard-intro", text: T(reviewingCode ? "wizardCodeReview" : "wizardSimpleIntro") })
    );
    const pack = store.currentPack();
    function displayInstruction(value) {
      if (!pack || value !== pack.defaultInstruction) return value;
      return value.replace(/通过 AC\d+(?:、AC\d+)* 验证/g, "通过项目检查");
    }
    const policy = pack ? scenarioPolicy(pack) : {
      makerChecker: store.draft.customMakerChecker,
      requiredApprovals: store.draft.requiredApprovals,
    };
    if (store.policyUnavailable() || policy.makerChecker) {
      panel.append(el("p", {
        className: "ac-inline-note",
        attrs: { "data-simple-policy": "true", role: "status" },
        text: store.policyUnavailable() ? T("wizardSimplePolicyUnavailable") :
          T("wizardSimplePolicyTeam", { count: policy.requiredApprovals }),
      }));
    }
    if (!simpleReviewReady()) {
      const textarea = el("textarea", {
        className: "ac-wizard-textarea",
        id: "wizardRequirement",
        attrs: {
          "data-wizard-field": "requirement",
          "aria-label": T("wizardSimpleRequirementLabel"),
          placeholder: T("wizardSimplePlaceholder"),
          maxlength: String(REQUIREMENT_MAX_CHARS),
          rows: codeTestsMode ? "4" : "7",
        },
        text: displayInstruction(store.draft.requirement),
      });
      textarea.value = displayInstruction(store.draft.requirement);
      const agentDraftState = readAgentDraft();
      const busy = agentDraftState.inFlight;
      const localPlannerTool = nodes.projectTools.find((tool) =>
        tool.canWrite && tool.value === agentDraftState.harness
      ) || nodes.projectTools.find((tool) => tool.canWrite);
      const documentPlan = !codeTestsMode && !store.draft.scenarioPackId && simpleDelivery === "analysis";
      const preparingDocument = documentPlan && (state.documentStarter || !["codex", "claude"].includes(agentDraftState.harness));
      const progressKey = codeTestsMode ? "wizardCodePreparing" : preparingDocument ? "wizardDocumentPreparing" : "wizardAgentDraftBusy";
      const statusText = busy ? T(progressKey, { harness: agentDraftState.harness === "claude" ? "Claude" : "Codex" })
        : agentDraftState.error || agentDraftState.message || "";
      panel.append(
        el("label", { className: "ac-wizard-label", attrs: { for: "wizardRequirement" } }, [
          el("span", { text: T("wizardSimpleRequirementLabel") }),
          textarea,
          el("span", { className: "ac-hint", text: T("wizardSimpleRequirementHint") }),
          codeTestsMode && state.codeScope?.requirementChecks?.exampleIntegerRange &&
            el("span", { className: "ac-hint", text: T("reviewRange", {
              low: state.codeScope.requirementChecks.exampleIntegerRange[0],
              high: state.codeScope.requirementChecks.exampleIntegerRange[1],
            }) }),
          codeTestsMode && state.codeScope?.requirementChecks?.exampleFunction &&
            el("span", { className: "ac-hint", text: T("reviewExampleHint", { name: state.codeScope.requirementChecks.exampleFunction }) }),
        ]),
        ...simpleDeliveryFields(),
        el("p", { className: "ac-hint", attrs: { "data-simple-agent-hint": "true" },
          text: T(codeTestsMode ? "wizardCodeAgentHint" : "wizardSimpleAgentHint") }),
        el("div", { className: "ac-wizard-row" }, [
          ...nodes.projectTools.map((tool, index) => {
            const useDocument = documentPlan && !tool.readOnly && (state.documentStarter || !tool.canDraft);
            const name = toolName(tool.value);
            let action = tool.canDraft ? "wizard-agent-draft" : "wizard-tool-plan";
            let label = tool.canDraft ? (tool.value === "claude" ? "wizardSimpleDraftClaude" : "wizardSimpleDraftCodex")
              : tool.readOnly ? "wizardToolAnalyze" : "wizardToolPlan";
            let blocked = state.documentStarter && !useDocument;
            if (codeTestsMode) {
              action = "wizard-code-plan";
              label = tool.canWrite ? "wizardCodePlan" : "wizardCodeReadOnly";
              blocked = !tool.canWrite || simpleDelivery !== "code" || Boolean(sessions.id);
            } else if (useDocument) {
              action = "wizard-document-plan";
              label = "wizardDocumentPlan";
            }
            return el("button", {
              className: index === 0 ? "ac-button ac-primary" : "ac-button",
              id: tool.canDraft ? (tool.value === "claude" ? "wizardAgentDraftClaude" : "wizardAgentDraftCodex") : tool.id,
              attrs: { type: "button", "data-action": action, "data-harness": tool.value, disabled: busy || blocked },
              text: T(label, { name }),
            });
          }),
          ...(!nodes.projectTools.length ? [
            el("p", { className: "ac-inline-note", text: T("wizardWaitingForTools") }),
            el("button", { className: "ac-button", text: T("wizardRefreshTools"),
              attrs: { type: "button", "data-action": "wizard-discover-tools", disabled: busy } }),
          ] : []),
          ...(!state.documentStarter && !codeTestsMode && agentDraftState.error && nodes.projectTools.some((tool) => tool.value === agentDraftState.harness) ?
            [el("button", { className: "ac-button", text: T("wizardRulePlan"),
              attrs: { type: "button", "data-action": "wizard-tool-plan", "data-harness": agentDraftState.harness } })] : []),
          ...(simpleDelivery === "code" && codeMode === "agent" && localPlannerTool ?
            [el("button", { className: "ac-button", id: "wizardLocalPlan", text: T("wizardLocalPlan"),
              attrs: { type: "button", "data-action": "wizard-local-plan",
                "data-harness": localPlannerTool.value, disabled: busy } })] : []),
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
    const instruction = (simpleDelivery === "analysis" || simpleMaterials.length) && state.originalRequirement
      ? state.originalRequirement : store.draft.goal.instructionRef || store.draft.requirement;
    const allow = (store.draft.goal.allow || []).map((c) => String(c.objectRef || "").replace(/^path:/, "")).filter(Boolean);
    const deny = (store.draft.goal.deny || []).map((c) => String(c.objectRef || "").replace(/^path:/, "")).filter(Boolean);
    const pathList = (items) =>
      items.length
        ? el("ul", { className: "ac-preflight-list" }, items.map((item) => el("li", { className: "ac-preflight-item", text: item })))
        : null;
    const section = el("section", { className: "ac-wizard-section", id: "wizardSimpleReview" }, reviewingCode ? [] : [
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
      el("p", { className: "ac-hint", text: [targetHost || targetProject, toolName(store.draft.execution.harness)].filter(Boolean).join(" · ") }),
      el("details", {
        className: "ac-simple-target",
        id: "wizardSimpleTarget",
        attrs: {
          "data-simple-target": "true",
          "data-simple-target-project": targetProject,
          "data-simple-target-node": targetNode,
          "data-simple-target-host": targetHost,
        },
      }, [
        el("summary", { text: T("wizardSimpleTargetTitle") }),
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
      el("p", { text: displayInstruction(instruction) }),
      el("h4", { text: T(codePlan ? "wizardCodePath" : "wizardSimpleAllow") }),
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
    if (simpleDelivery === "code" && !codePlan && nodes.nodeSelectionReady()) {
      const list = sessions.list;
      if (sessions.id || list.items.length || list.hasMore || list.status === "error") {
        section.append(sessionFields());
      }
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
    const acceptanceFacts = simpleAcceptanceFacts();
    const catalog = acceptanceFacts.catalog;
    const selectedRefs = acceptanceFacts.selected;
    const catalogIds = new Set(catalog.map((check) => check.acceptanceId));
    const matchingChecks = acceptanceFacts.matching;
    let simpleAcceptanceBlocked = false;
    if (codePlan) {
      section.append(
        el("h4", { text: T("wizardSimpleAcceptanceChecks") }),
        el("p", { className: "ac-inline-note", attrs: { "data-simple-code": "true" },
          text: state.plannedCodeScope ? T("wizardCodeChecks", state.plannedCodeScope) : T("wizardCodeChanged") }),
        state.requirementPlan
          ? requirementReview(T, state.requirementPlan, store.draft.goal.instructionRef, true)
          : el("p", { className: "ac-hint", text: T("wizardCodeCoverage") })
      );
    } else if (catalog.length) {
      section.append(
        el("h4", { text: T("wizardSimpleAcceptanceChecks") }),
        el("p", { className: "ac-hint", text: T("wizardSimpleAcceptanceChecksHint") }),
        el("div", {
          className: "ac-wizard-row",
          id: "wizardSimpleAcceptanceChoices",
          attrs: { "data-simple-acceptance-catalog": "true" },
        }, catalog.filter((check) => matchingChecks.includes(check) ||
          selectedRefs.includes(check.acceptanceId)).map((check) => {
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
              el("strong", { text: check.summary || check.paths.join(", ") || T("wizardSimpleCheckUnnamed") }),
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
      const mismatched = acceptanceFacts.mismatched;
      if (mismatched.length) {
        const mismatchPaths = Array.from(new Set(mismatched.flatMap((check) => check.paths)));
        section.append(
          el("div", {
            className: "ac-inline-note",
            attrs: { "data-tone": "warning", "data-simple-acceptance-mismatch": "true" },
            text: T("wizardSimpleAcceptanceMismatch", { paths: mismatchPaths.join(", ") }),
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
    if (!deliveryCovered(acceptanceFacts) && nodes.nodeSelectionReady()) {
      simpleAcceptanceBlocked = true;
      section.append(el("p", {
        className: "ac-inline-note",
        attrs: { "data-simple-incomplete": "true", role: "alert" },
        text: codePlan ? T("wizardCodeChanged") : T("wizardSimpleAnalysisIncomplete", { path: simpleAnalysisOutputPath() }),
      }));
    }
    if (!codePlan && !catalog.length && nodes.nodeSelectionReady()) {
      section.append(el("p", { className: "ac-hint", text: T("wizardSimpleChecksUnavailable") }));
    }
    if (nodes.nodesState.status !== "loading" && !nodes.nodeSelectionReady()) {
      section.append(el("p", { className: "ac-inline-note", text: T("wizardSimpleNoNode") }));
    }
    const assumptionsBlock = agentAssumptionsBlock({ personal: true });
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
      ...(!policy.makerChecker && !store.policyUnavailable() ? [el("label", { className: "ac-confirm-box", attrs: { for: "wizardSimpleAuto" } }, [
        el("input", {
          attrs: { type: "checkbox", id: "wizardSimpleAuto", checked: simpleAuto ? "checked" : undefined },
        }),
        el("span", {}, [
          el("strong", { text: T("wizardSimpleAuto") }),
          el("span", { className: "ac-hint", text: ` ${T("wizardSimpleAutoHint")}` }),
        ]),
      ])] : []),
      ...(!codePlan && !pack && !policy.makerChecker && !store.policyUnavailable() ? [el("label", {
        className: "ac-simple-auto-final",
        attrs: {
          for: "wizardSimpleAutoAcceptFinal",
          id: "wizardSimpleAutoAcceptFinalBox",
          hidden: simpleAuto ? undefined : "hidden",
        },
      }, [
        el("input", {
          attrs: {
            type: "checkbox",
            id: "wizardSimpleAutoAcceptFinal",
            checked: simpleAutoAcceptFinal ? "checked" : undefined,
          },
        }),
        el("span", {}, [
          el("strong", { text: T("wizardSimpleAutoAcceptFinal") }),
          el("span", { className: "ac-hint", text: ` ${T("wizardSimpleAutoAcceptFinalHint")}` }),
        ]),
      ])] : []),
      ...(simpleErrorBlock() ? [simpleErrorBlock()] : []),
      el("div", { className: "ac-wizard-actions" }, [
        el("button", {
          className: "ac-button",
          id: "wizardSimpleEdit",
          attrs: { type: "button", "data-action": "wizard-simple-edit" },
          text: T(codePlan ? "wizardCodeEdit" : "wizardSimpleEdit"),
        }),
        el("button", {
          className: "ac-button ac-primary",
          id: "wizardSimpleRun",
          attrs: {
            type: "button",
            "data-action": "wizard-simple-run",
            disabled: createState.submitting || state.refreshing || store.policyUnavailable() ||
              (simpleDelivery === "code" && sessions.blocked) ||
              !nodes.nodeSelectionReady() || !checks.preflightResult.ok || !allow.length || simpleAcceptanceBlocked ? "disabled" : undefined,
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
