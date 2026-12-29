import { el } from "../core/dom.js";
import { WIZARD_STEPS } from "../core/goal.js";

// Compose the four advanced panels and the mode switch.
export function createAdvancedView({ ui, store, request, contract, execution, review }) {
  const { T } = ui;

  function stepperButton(step) {
    const { draft } = store;
    const complete =
      step < draft.step ||
      (step === 1 && Boolean(draft.requirement.trim()) && Boolean(draft.compiledRequirement));
    return el(
      "button",
      {
        className: "ac-step",
        attrs: {
          type: "button",
          "data-wizard-step": String(step),
          "aria-current": draft.step === step ? "step" : undefined,
          "data-complete": complete ? "true" : "false",
          "data-step-label": T(`wizardStep${step}`),
        },
      },
      [
        el("span", { className: "ac-step-num", text: String(step) }),
        el("span", { text: T(`wizardStep${step}`) }),
      ]
    );
  }

  function renderAdvanced() {
    const panels = [
      request.renderStep1(),
      contract.renderStep2(),
      execution.renderStep3(),
      review.renderStep4(),
    ];
    for (const panel of panels) {
      const step = Number(panel.getAttribute("data-wizard-panel"));
      panel.hidden = step !== store.draft.step;
    }
    const nav = el("nav", {
      className: "ac-wizard-stepper",
      attrs: { "aria-label": T("wizardStepAria"), "data-wizard-stepper": "true" },
    });
    for (const step of WIZARD_STEPS) nav.append(stepperButton(step));
    const children = [
      nav,
      ...panels,
      el("div", { className: "ac-wizard-row" }, [
        el("button", {
          className: "ac-button ac-subtle",
          id: "wizardSwitchSimple",
          attrs: { type: "button", "data-action": "wizard-switch-simple" },
          text: T("wizardSimpleSwitchSimple"),
        }),
      ]),
      el("p", { className: "ac-wizard-note", text: T("wizardNoAutoCreate") }),
    ];
    ui.root.replaceChildren(...children);
  }

  return { renderAdvanced };
}
