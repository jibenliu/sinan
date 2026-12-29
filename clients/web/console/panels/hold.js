import { byId, el } from "../core/dom.js";
import { uiButton } from "../core/ui.js";
import { holdEligibility } from "../core/workbench.js";
import { wbPhaseText, wbBadge } from "./common.js";
import { phaseTone } from "../shell/dom.js";
import { t } from "../shell/language.js";

export function createHoldPanel({ getWorkbench }) {
  function renderWorkbenchHold(task) {
    const wb = getWorkbench();
    const mount = byId("consoleHoldMount");
    if (!mount) return;
    const hold = wb.hold;
    const holdInfo = holdEligibility(task);
    const holdNotice = hold.notice
      ? t(hold.notice.key, {
          ...hold.notice.params,
          phase: wbPhaseText(hold.notice.params.phase),
        })
      : "";
    const holdError = hold.error ? t(hold.error.key, hold.error.params) : "";
    const holdChildren = [];
    if (holdInfo.available) {
      holdChildren.push(
        el("div", { className: "ac-wb-head" }, [
          el("h2", { className: "ac-wb-title", id: "consoleHoldTitle", text: t("wbHoldLegend") }),
          wbBadge(wbPhaseText(holdInfo.phase || task.phase), phaseTone(holdInfo.phase || task.phase)),
        ]),
        el("p", { className: "ac-wb-hint", id: "consoleHoldNote", text: t("wbHoldNote") }),
        el("div", { className: "ac-wb-actions" }, [
          uiButton({
            id: "consoleHoldButton",
            label: hold.inFlight ? t("wbHoldSubmitting") : t("wbHoldSubmit"),
            variant: "secondary",
            size: "md",
            disabled: hold.inFlight,
            attrs: {
              "data-wb-action": "hold",
              "data-focus-key": "hold-submit",
              "aria-busy": hold.inFlight ? "true" : undefined,
            },
          }),
        ]),
        el("p", { className: "ac-wb-hint", id: "consoleHoldSubmitHint", text: t("wbHoldSubmitHint") })
      );
    } else {
      holdChildren.push(
        el("div", {
          className: "ac-wb-head",
          id: "consoleHoldHead",
        }, [
          el("h2", { className: "ac-wb-title", id: "consoleHoldTitle", text: t("wbHoldLegend") }),
        ]),
        el("p", {
          className: "ac-wb-empty ac-state-unavailable",
          id: "consoleHoldUnavailable",
          attrs: { role: "status", "data-hold-phase": holdInfo.phase, "data-state": "unavailable" },
          text: t("wbHoldUnavailable", { phase: wbPhaseText(holdInfo.phase) }),
        })
      );
    }
    if (holdInfo.available || hold.inFlight || hold.notice) {
      holdChildren.push(
        el("p", {
          className: "ac-wb-status",
          id: "consoleHoldNotice",
          attrs: { role: "status", "aria-live": "polite", tabindex: "-1" },
          text: hold.inFlight ? t("wbHoldSubmitting") : holdNotice,
        })
      );
    }
    if (holdError) {
      holdChildren.push(
        el("div", {
          className: "ac-wb-alert ac-notice",
          id: "consoleHoldError",
          attrs: { role: "alert", "data-code": hold.error.code || "", "data-tone": "error", tabindex: "-1" },
        }, [el("strong", { text: t("wbHoldErrorTitle") }), el("span", { text: holdError })])
      );
    }
    mount.replaceChildren(
      el("div", {
        className: "ac-wb-handoff-block ac-hold-block",
        id: "consoleHoldArea",
        attrs: {
          "data-hold-available": holdInfo.available ? "true" : "false",
          "data-hold-phase": holdInfo.phase,
        },
      }, holdChildren)
    );
  }

  return { renderWorkbenchHold };
}
