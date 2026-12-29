// Own one wizard instance and destroy it when leaving create mode.

import { takeContinuation } from "../app/state.js";
import { t } from "./language.js";
import { createWizard } from "../wizard.js";

export function createWizardHost({ readWorkspace, bridge, handleWizardCreated, handleWizardCancel }) {
  let wizardController = null;
  let wizardContainer = null;
  let wizardScope = "";

  function ensureWizard(container) {
    const state = readWorkspace();
    if (!container) return;
    const scope = JSON.stringify([state.project, state.actor]);
    // A project or account change invalidates in-flight material and draft
    // lookups, cached sessions, node recommendations and the current review.
    if (wizardController && wizardScope !== scope) destroyWizard();
    if (!wizardController) {
      wizardScope = scope;
      wizardContainer = container;
      wizardController = createWizard({
        container,
        continuation: takeContinuation(),
        bridge,
        getTranslator: () => t,
        getScenarioPacks: () => {
          try {
            const packs = bridge.getScenarioPacks ? bridge.getScenarioPacks() : null;
            return packs && Array.isArray(packs.items) ? packs.items : [];
          } catch {
            return [];
          }
        },
        projectId: state.project,
        actor: state.actor,
        onCreated: handleWizardCreated,
        onCancel: handleWizardCancel,
      });
      wizardController.mount();
    } else {
      if (wizardContainer !== container) {
        wizardContainer = container;
        wizardController.attach(container);
      }
      wizardController.setTranslator(() => t);
    }
  }

  function destroyWizard({ flush = true } = {}) {
    if (!wizardController) return;
    try {
      wizardController.destroy({ flush });
    } catch {
      // The controller is discarded even if cleanup fails.
    }
    wizardController = null;
    wizardContainer = null;
  }

  return { ensureWizard, destroyWizard };
}
