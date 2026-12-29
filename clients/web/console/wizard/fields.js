import { hasPermissionClauses } from "../core/goal.js";
import { el } from "../core/dom.js";

// Shared focus handling, notices and agent assumptions.
export function createWizardFields({ ui, store }) {
  const { T } = ui;

  function isFocusableTarget(node) {
    if (!node || typeof node.focus !== "function") return false;
    try {
      if (node.hidden) return false;
      if (node.disabled) return false;
      if (node.closest && node.closest("[data-wizard-panel][hidden]")) return false;
      if (node.closest && node.closest("details:not([open])")) return false;
      return true;
    } catch {
      return false;
    }
  }

  function activePanel() {
    if (!ui.root) return null;
    try {
      return ui.root.querySelector("[data-wizard-panel]:not([hidden])");
    } catch {
      return null;
    }
  }

  function focusStepPanel(step) {
    if (!ui.root) return false;
    try {
      const panel = ui.root.querySelector(`[data-wizard-panel="${Number(step) || 1}"]`);
      if (panel && typeof panel.focus === "function") {
        panel.focus({ preventScroll: true });
        return true;
      }
    } catch {
      // Best-effort.
    }
    return false;
  }

  function focusElement(selector) {
    if (!ui.root || typeof selector !== "string") return false;
    try {
      let target = ui.root.querySelector(selector);
      if (!isFocusableTarget(target)) target = null;
      if (!target) {
        const panel = activePanel();
        if (panel) {
          target = panel.querySelector(selector);
          if (!isFocusableTarget(target)) target = null;
        }
      }
      if (!target) {
        target = activePanel();
      }
      if (isFocusableTarget(target)) {
        target.focus({ preventScroll: true });
        return true;
      }
    } catch {
      // Focus is best-effort.
    }
    return false;
  }

  function draftNoticeBlock() {
    const { draft } = store;
    const hasDraftContent = Boolean(
      draft.requirement.trim() ||
        hasPermissionClauses(draft.goal) ||
        (Array.isArray(draft.requirements) && draft.requirements.length)
    );
    if (!store.draftNotice && !store.draftStatus && !hasDraftContent) {
      return el("span", { hidden: true, attrs: { "data-draft-notice": "empty" } });
    }
    const box = el("div", { className: "ac-inline-note", attrs: { "data-tone": "info" } }, [
      store.draftNotice ? el("span", { text: T(store.draftNotice) }) : null,
      el("span", {
        id: "wizardDraftStatus",
        attrs: { "aria-live": "polite" },
        text: store.draftStatus ? `${store.draftStatus ? " " : ""}${T(store.draftStatus)}` : "",
      }),
    ].filter(Boolean));
    if (store.draftNotice || hasDraftContent) {
      box.append(
        " ",
        el("button", {
          className: "ac-button ac-subtle",
          attrs: { type: "button", "data-action": "wizard-discard-draft" },
          text: T("wizardDraftDiscard"),
        })
      );
    }
    return box;
  }

  function stepErrorBlock() {
    if (!ui.stepError) {
      return el("span", { hidden: true, attrs: { "data-step-error": "empty" } });
    }
    return el("div", {
      className: "ac-wizard-error",
      attrs: { role: "alert", tabindex: "-1", "data-step-error": "true" },
      text: ui.stepError,
    });
  }

  function agentAssumptions({ personal = false } = {}) {
    const { draft } = store;
    const warnings = Array.isArray(draft.warnings) ? draft.warnings : [];
    const out = [];
    for (const warning of warnings) {
      if (typeof warning !== "string") continue;
      if (warning.startsWith("AGENT_ASSUMPTION:")) {
        const text = warning.slice("AGENT_ASSUMPTION:".length).trim();
        if (text) out.push(text);
      } else if (!personal && warning.startsWith("AGENT_AC_DEFAULT:")) {
        const text = warning.slice("AGENT_AC_DEFAULT:".length).trim();
        if (text) out.push(text);
      }
    }
    return out;
  }

  function agentAssumptionsBlock(options) {
    const assumptions = agentAssumptions(options);
    if (!assumptions.length) return null;
    const details = el("details", {
      className: "ac-wizard-json",
      id: "wizardAgentAssumptions",
      attrs: { "data-agent-assumptions": "true" },
    });
    details.append(
      el("summary", { text: T("wizardAgentAssumptionsTitle", { count: assumptions.length }) }),
      el("p", { className: "ac-hint", text: T("wizardAgentAssumptionsHint") }),
      el(
        "ul",
        { className: "ac-preflight-list" },
        assumptions.map((assumption) =>
          el("li", {
            className: "ac-preflight-item",
            attrs: { "data-severity": "info", "data-agent-assumption": "true" },
            text: assumption,
          })
        )
      )
    );
    return details;
  }

  return {
    focusElement, agentAssumptionsBlock, focusStepPanel, draftNoticeBlock,
    stepErrorBlock, isFocusableTarget, activePanel,
  };
}
