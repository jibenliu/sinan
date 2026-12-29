/*
 * Natural-language create wizard. Each instance owns its lifecycle and controllers.
 *
 * Uses the pure model/preflight in core/goal.js and calls the coordinator
 * through ACBridge. Requests include
 *   - POST /v1/goals/compile (stateless; no loaded task or default Goal dependency)
 *   - POST /v1/goal-drafts (explicit drafting request)
 *   - GET  /v1/projects/{project}/nodes (+ ?harness=&requiredMode=)
 *   - POST /v1/tasks (classic submission)
 *   - POST /v1/acceptance/preview and /v1/acceptance/tasks (opt-in projects)
 * No HTML sinks, no direct fetch, no storage outside prefs.js.
 */

import { createDraftStore, createDraftActions } from "./wizard/draft.js";
import { createWizardPreflight } from "./wizard/preflight.js";
import { createWizardFields } from "./wizard/fields.js";
import { createGoalEditor } from "./wizard/editor.js";
import { createNodePicker } from "./wizard/nodes.js";
import { createRuleCompiler } from "./wizard/compile.js";
import { createAcceptanceWizard } from "./wizard/acceptance.js";
import { createSimpleMode } from "./wizard/simple.js";
import { createAgentDraft } from "./wizard/agent-draft.js";
import { createTaskSubmission, createSubmissionState } from "./wizard/submit.js";
import { createStepNavigation } from "./wizard/navigation.js";
import { createRequestStep } from "./wizard/request.js";
import { createContractStep } from "./wizard/contract.js";
import { createExecutionStep } from "./wizard/execution.js";
import { createReviewStep } from "./wizard/review.js";
import { createAdvancedView } from "./wizard/advanced.js";
import { createWizardEvents } from "./wizard/events.js";
import { el } from "./core/dom.js";
import { cloneJson } from "./core/goal.js";

export function createWizard({
  container,
  bridge,
  getTranslator,
  getScenarioPacks,
  continuation = "",
  projectId = "P9",
  actor = "",
  onCreated,
  onCancel,
} = {}) {
  let t = getTranslator();
  let root = null;
  let attached = container;
  let destroyed = false;
  const createState = createSubmissionState();

  const T = (key, params = {}) => t(key, params);

  // One set of controllers per mountable wizard. Both views share the draft,
  // node lookup, validation and submission request. Only the host owns the DOM root.
  const ui = {
    T,
    bridge,
    render,
    get root() { return root; },
    get destroyed() { return destroyed; },
    stepError: "",
    advancedExecutionOpen: false,
  };
  const store = createDraftStore({ ui, projectId, actor, getScenarioPacks });
  const checks = createWizardPreflight({ ui, store, createState });
  const fields = createWizardFields({ ui, store });
  const editor = createGoalEditor({ ui, store, checks, fields, createState });
  const nodes = createNodePicker({ ui, store, checks, createState });
  const compiler = createRuleCompiler({ ui, store, editor, checks, fields, createState });
  const actions = createDraftActions({
    ui, store, compiler, editor, checks, fields, nodes, createState,
  });
  const simple = createSimpleMode({
    ui, store, nodes, fields, checks, compiler, createState,
    submitCreate: () => submission.submitCreate(),
    readAgentDraft: () => agent.agentDraftState,
  });
  const agent = createAgentDraft({ ui, store, simple, nodes, checks, createState });
  const submission = createTaskSubmission({
    ui, store, checks, nodes, fields, simple, createState, onCreated,
  });
  const acceptance = createAcceptanceWizard({
    ui, store, simple, compiler, submission, createState, nodes,
  });
  const navigation = createStepNavigation({
    ui, store, nodes, fields, editor, compiler, checks,
  });
  const request = createRequestStep({ ui, store, agent, compiler, fields });
  const contract = createContractStep({ ui, store, editor, compiler, fields, checks });
  const execution = createExecutionStep({ ui, store, nodes, fields });
  const review = createReviewStep({ ui, store, checks, nodes, editor, fields, createState });
  const advanced = createAdvancedView({ ui, store, request, contract, execution, review });
  const events = createWizardEvents({
    ui, store, navigation, compiler, fields, agent, simple, actions, nodes, editor,
    submission, checks, review, acceptance, onCancel,
  });

  let renderedStep = 0;

  function render({ preserveFocus = true } = {}) {
    if (destroyed) return;
    if (!root) {
      root = el("div", { className: "ac-wizard", id: "consoleWizard" });
      events.bindRoot();
    }
    if (attached && root.parentNode !== attached) {
      attached.replaceChildren(root);
    }
    const doc = globalThis.document;
    const active = doc && doc.activeElement && root.contains(doc.activeElement) ? doc.activeElement : null;
    const focusKey = active
      ? {
          id: active.id || "",
          action: active.getAttribute ? active.getAttribute("data-action") || "" : "",
          group: active.getAttribute ? active.getAttribute("data-group") || "" : "",
          nodeId: active.getAttribute
            ? active.getAttribute("data-node-choice") || active.getAttribute("data-node-id") || ""
            : "",
          clauseId: active.getAttribute
            ? active.getAttribute("data-clause-target") || active.getAttribute("data-clause-id") || ""
            : "",
          packId: active.getAttribute ? active.getAttribute("data-pack-id") || "" : "",
        }
      : null;
    const previousStep = renderedStep;
    const scrollY = globalThis.scrollY || 0;
    if (simple.simpleMode) {
      checks.rebuildPreflight();
      // A deep link or restored draft may already be on execution or review.
      // Rendering the default simple view must preserve the validated step.
      const simplePanel = acceptance.active ? acceptance.panel() : simple.renderSimple();
      root.replaceChildren(simplePanel);
      if (preserveFocus && active && active.tagName === "TEXTAREA" && active.id) {
        const replacement = root.querySelector(`#${active.id}`);
        if (replacement && !replacement.disabled) {
          replacement.focus({ preventScroll: true });
          replacement.setSelectionRange(active.selectionStart, active.selectionEnd);
        }
      }
      renderedStep = store.draft.step;
      return;
    }
    checks.rebuildPreflight();
    advanced.renderAdvanced();
    renderedStep = store.draft.step;
    if (preserveFocus && focusKey) {
      try {
        const candidates = [];
        if (focusKey.id) candidates.push(root.querySelector(`#${focusKey.id}`));
        if (focusKey.nodeId) {
          candidates.push(
            root.querySelector(
              `[data-action="wizard-select-node"][data-node-choice="${focusKey.nodeId}"]`
            )
          );
        }
        if (focusKey.clauseId && focusKey.action) {
          candidates.push(
            root.querySelector(
              `[data-action="${focusKey.action}"][data-clause-target="${focusKey.clauseId}"]`
            )
          );
        }
        if (focusKey.action && focusKey.packId) {
          candidates.push(
            root.querySelector(
              `[data-action="${focusKey.action}"][data-pack-id="${focusKey.packId}"]`
            )
          );
        }
        if (focusKey.action) {
          candidates.push(...root.querySelectorAll(`[data-action="${focusKey.action}"]`));
        }
        // Never restore focus into a hidden panel, closed <details> or disabled
        // control (e.g. the Next button from the previous step).
        let target = candidates.find((node) => fields.isFocusableTarget(node)) || null;
        if (target && target.disabled) target = null;
        if (target) {
          target.focus({ preventScroll: true });
        } else if (previousStep === store.draft.step) {
          const panel = fields.activePanel();
          if (panel && fields.isFocusableTarget(panel) && !(active && active.tagName === "TEXTAREA")) {
            panel.focus({ preventScroll: true });
          }
        }
      } catch {
        // Focus restore is best-effort.
      }
    }
    try {
      if (previousStep === store.draft.step && preserveFocus) {
        if (scrollY > 0) globalThis.scrollTo(0, scrollY);
      } else if (previousStep !== 0 && previousStep !== store.draft.step && preserveFocus) {
        globalThis.scrollTo(0, 0);
      }
    } catch {
      // Scrolling is best-effort.
    }
  }

  function mount() {
    if (!root) {
      root = el("div", { className: "ac-wizard", id: "consoleWizard" });
      events.bindRoot();
    }
    actions.initDraft();
    simple.restoreDelivery();
    // Import only editable context, never the old approval, execution identity,
    // private CLI history, write scopes, session or evidence. Preserve drafts.
    if (continuation && !store.draft.requirement && !store.draftNotice && !store.draft.scenarioPackId) {
      store.draft.requirement = continuation;
      store.draft.goal.instructionRef = continuation;
    } else if (continuation) {
      ui.stepError = T("resultDraftKept");
    }
    void acceptance.discover();
    if (attached) attached.replaceChildren(root);
    render({ preserveFocus: false });
    if (!store.scenarioPacks.length && bridge.loadScenarioPacks) {
      Promise.resolve()
        .then(() => bridge.loadScenarioPacks())
        .then(() => {
          if (destroyed) return;
          store.syncPackCatalog();
          if (store.scenarioPacks.length && !editor.editing) {
            const queryPack = store.scenarioFromQuery();
            if (
              queryPack &&
              !store.draft.scenarioPackId &&
              !store.draft.requirement.trim()
            ) {
              actions.selectScenario(queryPack.id);
              return;
            }
            render({ preserveFocus: false });
          }
        })
        .catch(() => {});
    }
    if (store.draft.step >= 3) nodes.loadNodes();
    return root;
  }

  function attach(newContainer) {
    attached = newContainer;
    if (root && attached) attached.replaceChildren(root);
  }

  function setTranslator(fn) {
    if (typeof fn === "function") t = fn;
    if (root) {
      // Localized stored notices use keys, so a re-render is enough.
      render({ preserveFocus: false });
    }
  }

  function destroy({ flush = true } = {}) {
    if (destroyed) return;
    acceptance.invalidate();
    compiler.cancelCompileTimer();
    if (flush) store.saveNow();
    destroyed = true;
    store.cancelSave();
    compiler.invalidateCompile();
    if (root && root.parentNode) root.parentNode.removeChild(root);
    root = null;
  }

  function snapshot() {
    const { draft } = store;
    return {
      step: draft.step,
      requirement: draft.requirement,
      goal: cloneJson(draft.goal),
      questions: draft.questions,
      warnings: draft.warnings,
      compiler: draft.compiler,
      fallback: draft.fallback,
      scenarioPackId: draft.scenarioPackId,
      clientTaskId: draft.clientTaskId,
      selectedNodeId: draft.selectedNodeId,
      customMakerChecker: draft.customMakerChecker,
      requiredApprovals: draft.requiredApprovals,
      confirmCreate: draft.confirmCreate,
      preflight: checks.preflightResult,
      createError: createState.error,
      createCode: createState.code,
      submitting: createState.submitting,
    };
  }

  return {
    mount,
    attach,
    render,
    setTranslator,
    destroy,
    flushDraft: store.saveNow,
    snapshot,
    element: () => root,
  };
}
