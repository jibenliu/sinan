import { el } from "../core/dom.js";
import { uiButton } from "../core/ui.js";
import { t } from "../shell/language.js";

function panelBadge(text, tone = "idle", extra = {}) {
  const dataset = {};
  for (const [key, value] of Object.entries(extra)) {
    if (value !== undefined && value !== null) dataset[key] = String(value);
  }
  return el("span", {
    className: `ac-badge ac-badge-${tone}`,
    text,
    dataset,
  });
}

function panelRetryButton(action, labelKey, id = undefined, focusKey = undefined) {
  const defaultFocusKey = action === "retry-sop" ? "sop-retry" : "evidence-retry";
  return uiButton({
    id: id || undefined,
    label: t(labelKey),
    variant: "secondary",
    size: "sm",
    attrs: {
      "data-action": action,
      "data-focus-key": focusKey || defaultFocusKey,
    },
  });
}

function renderPanelLoading(titleKey, loadingKey, panelAttrs, options = {}) {
  const isSop = titleKey === "sopTitle";
  const head = [
    el("h2", {
      className: "ac-stage2-title",
      id: isSop ? "consoleSopTitle" : "consoleEvidenceTitle",
      text: t(titleKey),
    }),
  ];
  if (isSop) {
    const loadingSource = panelBadge(t("sopSourceProjection"), "idle", {
      source: "sop-loading",
    });
    loadingSource.id = "consoleSopSourceBadge";
    head.push(loadingSource);
  }
  const loadingAttrs = isSop
    ? { "data-sop-loading": "true" }
    : { "data-evidence-loading": "true" };
  return el(
    "section",
    {
      className: "ac-stage2-panel",
      id: isSop ? "consoleSopPanel" : "consoleEvidencePanel",
      attrs: {
        ...panelAttrs,
        ...loadingAttrs,
        tabindex: "-1",
        "data-focus-key": isSop ? "sop-panel" : "evidence-panel",
      },
    },
    [
      el("div", { className: "ac-stage2-head" }, head),
      el("div", {
        className: "ac-state ac-state-loading",
        id: isSop ? "consoleSopLoading" : "consoleEvidenceLoading",
        attrs: { "data-state": "loading", "data-tone": "info", ...loadingAttrs },
      }, [
        el("p", { className: "ac-state-body", text: t(loadingKey) }),
      ]),
    ]
  );
}

export { renderPanelLoading, panelBadge, panelRetryButton };
