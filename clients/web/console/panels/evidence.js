// Read-only evidence bundle summary and assertion groups.

import { el } from "../core/dom.js";
import { cleanText, formatTime } from "../core/format.js";
import {
  assertionTone, assertionStatusLabelKey, latestEvidenceBundle, evidenceEligibleAttr,
  evidenceEligibilityLabelKey, evidenceEligibilityTone, shortDigest, groupAssertions,
  EVIDENCE_ASSERTION_GROUPS,
} from "../core/sop.js";
import { renderPanelLoading, panelBadge, panelRetryButton } from "./projection.js";
import { t } from "../shell/language.js";

function evidenceContentLink(taskId, ref, kind, labelKey, attrName) {
  if (!taskId || !/^[0-9a-f]{64}$/.test(String(ref || ""))) return null;
  return el("a", {
    className: "ac-evidence-content-link",
    attrs: {
      href: `/api/v1/tasks/${encodeURIComponent(taskId)}/evidence-artifacts/${ref}`,
      target: "_blank",
      rel: "noopener",
      [attrName]: ref,
      "data-evidence-content-kind": kind || "",
    },
    text: t(labelKey),
  });
}

function evidenceAssertionGroupNode(status, rows, taskId) {
  const tone = assertionTone(status);
  const group = el("section", {
    className: `ac-evidence-group ac-sop-tone-${tone}`,
    attrs: {
      "data-assertion-group": status,
      "data-group-count": String(rows.length),
      "data-tone": tone,
      "aria-label": t(assertionStatusLabelKey(status)),
    },
  });
  group.append(
    el("h4", { className: "ac-evidence-group-title" }, [
      el("span", { text: t(assertionStatusLabelKey(status)) }),
      el("span", { className: "ac-section-count", text: String(rows.length) }),
    ])
  );
  const list = el("ul", { className: "ac-evidence-list" });
  for (const assertion of rows) {
    const row = el("li", {
      className: "ac-evidence-assertion",
      attrs: {
        "data-assertion-id": assertion.assertionId,
        "data-assertion-status": assertion.status,
        "data-tone": tone,
        "data-focus-key": `assertion:${assertion.assertionId}`,
      },
    });
    row.append(
      el("div", { className: "ac-evidence-assertion-head" }, [
        el("code", { className: "ac-evidence-assertion-id", text: assertion.assertionId }),
        el("span", { className: `ac-badge ac-badge-${tone}`, attrs: { "data-assertion-status-label": "true" }, text: t(assertionStatusLabelKey(assertion.status)) }),
      ]),
      el("div", { className: "ac-evidence-field" }, [
        el("span", { className: "ac-evidence-field-label", text: t("evidenceExpected") }),
        el("pre", { className: "ac-evidence-value", attrs: { "data-assertion-expected": "true", "data-focus-key": `assertion:${assertion.assertionId}:expected` }, text: assertion.expected || "—" }),
      ]),
      el("div", { className: "ac-evidence-field" }, [
        el("span", { className: "ac-evidence-field-label", text: t("evidenceActual") }),
        el("pre", { className: "ac-evidence-value", attrs: { "data-assertion-actual": "true", "data-focus-key": `assertion:${assertion.assertionId}:actual` }, text: assertion.actual || "—" }),
      ]),
      el("div", { className: "ac-evidence-meta" }, [
        assertion.source
          ? el("span", { className: "ac-evidence-meta-item", attrs: { "data-assertion-source": assertion.source } }, [
              el("span", { className: "ac-evidence-meta-label", text: t("evidenceSource") }),
              el("span", { className: "ac-evidence-meta-value", text: assertion.source }),
            ])
          : null,
        assertion.evidenceRef
          ? el("span", { className: "ac-evidence-meta-item", attrs: { "data-assertion-evidence-ref": assertion.evidenceRef } }, [
              el("span", { className: "ac-evidence-meta-label", text: t("evidenceEvidenceRef") }),
              el("span", { className: "ac-evidence-meta-value", text: assertion.evidenceRef }),
            ])
          : null,
        assertion.verifierVersion
          ? el("span", { className: "ac-evidence-meta-item", attrs: { "data-assertion-verifier": assertion.verifierVersion } }, [
              el("span", { className: "ac-evidence-meta-label", text: t("evidenceVerifier") }),
              el("span", { className: "ac-evidence-meta-value", text: assertion.verifierVersion }),
            ])
          : null,
        assertion.contentRef
          ? el("span", { className: "ac-evidence-meta-item" }, [
              el("span", { className: "ac-evidence-meta-label", text: t("evidenceContent") }),
              evidenceContentLink(
                taskId,
                assertion.contentRef,
                assertion.contentKind,
                "evidenceFullContent",
                "data-assertion-content-ref"
              ),
            ])
          : null,
      ].filter(Boolean)),
    );
    list.append(row);
  }
  group.append(list);
  return group;
}

function renderEvidencePanel(entry) {
  const data = entry.data;
  const latest = latestEvidenceBundle(data);
  const loading = entry.status === "loading" && !data;
  const errorNoData = entry.status === "error" && !data;
  let stateName = "loading";
  if (data) stateName = latest ? "ok" : "empty";
  if (errorNoData) stateName = "error";
  if (loading) stateName = "loading";
  const eligibleValue = latest ? evidenceEligibleAttr(latest) : "unknown";
  const attrs = {
    "data-evidence-panel": "true",
    "data-evidence-state": stateName,
    "data-evidence-eligible": eligibleValue,
    "data-evidence-bundle-count": String(data && Array.isArray(data.bundles) ? data.bundles.length : 0),
    "data-evidence-stale": entry.stale ? "true" : "false",
    "data-evidence-error": entry.status === "error" ? "true" : "false",
  };
  if (loading) {
    return renderPanelLoading("evidenceTitle", "evidenceLoading", { ...attrs, "data-evidence-state": "loading" });
  }
  if (errorNoData) {
    return el("section", { className: "ac-stage2-panel", id: "consoleEvidencePanel", attrs: { ...attrs, tabindex: "-1", "data-focus-key": "evidence-panel" } }, [
      el("div", { className: "ac-stage2-head" }, [
        el("h2", { className: "ac-stage2-title", id: "consoleEvidenceTitle", text: t("evidenceTitle") }),
        panelBadge(t("evidenceErrorTitle"), "warning", { source: "evidence-error" }),
      ]),
      el("div", {
        className: "ac-state ac-state-error",
        id: "consoleEvidenceError",
        attrs: { role: "alert", tabindex: "-1", "data-evidence-error": "true", "data-state": "error" },
      }, [
        el("strong", { className: "ac-state-title", text: t("evidenceErrorTitle") }),
        el("p", { className: "ac-state-body", text: entry.error || t("evidenceErrorTitle") }),
        panelRetryButton("retry-evidence", "evidenceRetry", "consoleEvidenceRetry", "evidence-retry"),
      ]),
    ]);
  }
  if (!data) return renderPanelLoading("evidenceTitle", "evidenceLoading", attrs);
  const panel = el("section", {
    className: "ac-stage2-panel ac-evidence-panel-compact",
    id: "consoleEvidencePanel",
    attrs: { ...attrs, tabindex: "-1", "data-focus-key": "evidence-panel" },
  });
  const headBadges = [];
  if (latest) {
    const badge = panelBadge(t(evidenceEligibilityLabelKey(latest)), evidenceEligibilityTone(latest), { eligible: eligibleValue });
    badge.id = "consoleEvidenceEligibility";
    badge.dataset.eligible = eligibleValue;
    headBadges.push(badge);
  } else {
    headBadges.push(panelBadge(t("evidenceEligibilityUnknown"), "idle", { eligible: "unknown" }));
  }
  panel.append(
    el("div", { className: "ac-stage2-head" }, [
      el("h2", { className: "ac-stage2-title", id: "consoleEvidenceTitle", text: t("evidenceTitle") }),
      ...headBadges,
    ])
  );
  if (entry.stale || entry.status === "error") {
    panel.append(
      el("div", {
        className: "ac-inline-note ac-stage2-stale ac-notice",
        id: "consoleEvidenceStale",
        attrs: { "data-tone": "warning", "data-evidence-stale": "true" },
      }, [
        el("span", { text: t("evidenceStale", { error: entry.error || t("evidenceErrorTitle") }) }),
        panelRetryButton("retry-evidence", "evidenceRetry", undefined, "evidence-retry-inline"),
      ])
    );
  }
  if (!latest) {
    panel.append(
      el("div", {
        className: "ac-state ac-state-empty",
        attrs: { "data-tone": "info", "data-evidence-empty": "true", "data-state": "empty" },
      }, [
        el("p", { className: "ac-state-body", id: "consoleEvidenceEmpty", text: t("evidenceEmpty") }),
        el("p", { className: "ac-hint", text: t("evidenceContextNote") }),
      ])
    );
    if (data.truncated) {
      panel.append(el("p", { className: "ac-hint", attrs: { "data-evidence-truncated": "true" }, text: t("evidenceTruncated") }));
    }
    return panel;
  }
  const bundle = latest;
  const digestFull = bundle.digest || "—";
  const digestShort = shortDigest(digestFull);
  const meta = el("div", {
    className: "ac-evidence-meta ac-evidence-summary-bar",
    id: "consoleEvidenceLatest",
    attrs: {
      "data-bundle-id": bundle.bundleId,
      "data-run-id": bundle.runId || "",
      "data-goal-version": bundle.goalVersion || "",
      "data-plan-ref": bundle.planRef || "",
      "data-workspace-rev": bundle.workspaceRev || "",
      "data-acceptance-eligible": bundle.acceptanceEligible ? "true" : "false",
      "data-created-at": bundle.createdAt || "",
    },
  });
  meta.append(
    el("span", { className: "ac-evidence-meta-item", attrs: { title: digestFull } }, [
      el("span", { className: "ac-evidence-meta-label", text: t("evidenceDigest") }),
      el("code", { className: "ac-evidence-meta-value", attrs: { "data-evidence-digest": digestShort, "data-digest-full": digestFull }, text: digestShort || "—" }),
    ]),
    el("span", { className: "ac-evidence-meta-item" }, [
      el("span", { className: "ac-evidence-meta-label", text: t("evidenceBundle") }),
      el("span", { className: "ac-evidence-meta-value", attrs: { "data-evidence-bundle-id": bundle.bundleId || "" }, text: cleanText(bundle.bundleId || "—", 64) }),
    ]),
    el("span", { className: "ac-evidence-meta-item" }, [
      el("span", { className: "ac-evidence-meta-label", text: t("evidenceCreated") }),
      el("span", { className: "ac-evidence-meta-value", attrs: { "data-evidence-created-at": bundle.createdAt || "" }, text: formatTime(bundle.createdAt) || cleanText(bundle.createdAt || "—", 64) }),
    ]),
    el("span", { className: "ac-evidence-meta-item" }, [
      el("span", { className: "ac-evidence-meta-label", text: t("evidenceRun") }),
      el("span", { className: "ac-evidence-meta-value", attrs: { "data-evidence-run-id": bundle.runId || "" }, text: cleanText(bundle.runId || "—", 128) }),
    ]),
    el("span", { className: "ac-evidence-meta-item" }, [
      el("span", { className: "ac-evidence-meta-label", text: t("evidenceGoalVersion") }),
      el("span", { className: "ac-evidence-meta-value", attrs: { "data-evidence-goal-version": bundle.goalVersion || "" }, text: cleanText(bundle.goalVersion || "—", 32) }),
    ]),
    el("span", { className: "ac-evidence-meta-item" }, [
      el("span", { className: "ac-evidence-meta-label", text: t("evidencePlan") }),
      el("span", { className: "ac-evidence-meta-value", attrs: { "data-evidence-plan-ref": bundle.planRef || "" }, text: cleanText(bundle.planRef || "—", 32) }),
    ]),
    el("span", { className: "ac-evidence-meta-item" }, [
      el("span", { className: "ac-evidence-meta-label", text: t("evidenceWorkspaceRev") }),
      el("span", { className: "ac-evidence-meta-value", attrs: { "data-evidence-workspace-rev": bundle.workspaceRev || "" }, text: cleanText(bundle.workspaceRev || "—", 64) }),
    ]),
    bundle.contentRef
      ? el("span", { className: "ac-evidence-meta-item" }, [
          el("span", { className: "ac-evidence-meta-label", text: t("evidenceBundleContent") }),
          evidenceContentLink(
            data.taskId,
            bundle.contentRef,
            bundle.contentKind,
            "evidenceFullBundleContent",
            "data-bundle-content-ref"
          ),
        ])
      : null
  );
  const grouped = groupAssertions(bundle);
  const counts = el("div", { className: "ac-evidence-counts", id: "consoleEvidenceAssertionCounts", attrs: { "aria-label": t("evidenceCountsLabel") } });
  for (const status of EVIDENCE_ASSERTION_GROUPS) {
    const tone = assertionTone(status);
    counts.append(
      panelBadge(
        `${t(assertionStatusLabelKey(status))}: ${grouped.counts[status]}`,
        grouped.counts[status] ? tone : "idle",
        { assertionCount: status, assertionCountValue: String(grouped.counts[status]), count: String(grouped.counts[status]) }
      )
    );
  }
  meta.append(counts);
  panel.append(meta, el("p", { className: "ac-hint", id: "consoleEvidenceContextNote", text: t("evidenceContextNote") }));
  if (Array.isArray(data.bundles) && data.bundles.length > 1) {
    panel.append(el("p", { className: "ac-hint", attrs: { "data-evidence-bundle-count-note": "true" }, text: t("evidenceBundleCount", { count: data.bundles.length }) }));
  }

  // FAIL + UNKNOWN assertions are inline (needs attention); PASS is behind a
  // collapsed disclosure so the default view stays compact.
  const attentionStatuses = ["FAIL", "UNKNOWN"];
  const attentionRows = attentionStatuses.flatMap((status) => grouped.groups[status] || []);
  const passRows = grouped.groups.PASS || [];
  panel.append(
    el("div", { className: "ac-stage2-section ac-evidence-attention" }, [
      el("h3", { className: "ac-stage2-subtitle", text: t("evidenceSummaryNeedsAttention") }),
      attentionRows.length
        ? el("div", { className: "ac-evidence-assertions", id: "consoleEvidenceAssertions" }, attentionStatuses.map((status) => {
            const rows = grouped.groups[status] || [];
            return rows.length ? evidenceAssertionGroupNode(status, rows, data.taskId) : null;
          }).filter(Boolean))
        : el("div", { id: "consoleEvidenceAssertions" }, [
            el("p", { className: "ac-hint", id: "consoleEvidenceAllClear", text: t("evidenceSummaryAllClear") }),
          ]),
    ])
  );
  if (!grouped.counts.total) {
    panel.append(el("p", { className: "ac-hint", id: "consoleEvidenceAssertionsNone", text: t("evidenceAssertionsNone") }));
  }
  panel.append(
    el("details", { className: "ac-disclosure ac-evidence-pass", id: "consoleEvidencePassDetails", attrs: { "data-wb-disclosure": "evidence-pass" } }, [
      el("summary", { className: "ac-disclosure-summary", id: "consoleEvidencePassSummary", text: t("evidencePassSummary", { count: String(passRows.length) }) }),
      el("div", { className: "ac-disclosure-body", id: "consoleEvidencePassAssertions" }, passRows.length
        ? [evidenceAssertionGroupNode("PASS", passRows, data.taskId)]
        : [el("p", { className: "ac-hint", id: "consoleEvidencePassNone", text: t("evidencePassNone") })]),
    ])
  );
  if (bundle.unresolvedEffects && bundle.unresolvedEffects.length) {
    panel.append(
      el("div", { className: "ac-stage2-section ac-evidence-extra" }, [
        el("h3", { className: "ac-stage2-subtitle", text: t("evidenceUnresolvedTitle") }),
        el("ul", { className: "ac-evidence-list", id: "consoleEvidenceUnresolved" }, bundle.unresolvedEffects.map((item) =>
          el("li", { attrs: { "data-evidence-unresolved-item": "true" }, text: item })
        )),
      ])
    );
  }
  if (bundle.missingAssertions && bundle.missingAssertions.length) {
    panel.append(
      el("div", { className: "ac-stage2-section ac-evidence-extra" }, [
        el("h3", { className: "ac-stage2-subtitle", text: t("evidenceMissingTitle") }),
        el("ul", { className: "ac-evidence-list", id: "consoleEvidenceMissing" }, bundle.missingAssertions.map((item) =>
          el("li", { attrs: { "data-evidence-missing-item": "true" }, text: item })
        )),
      ])
    );
  }
  if (data.truncated) {
    panel.append(el("p", { className: "ac-inline-note ac-notice", attrs: { "data-tone": "warning", "data-evidence-truncated": "true" }, text: t("evidenceTruncated") }));
  }
  return panel;
}

export { renderEvidencePanel };
