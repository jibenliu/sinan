import { el, byId } from "../core/dom.js";
import { uiButton } from "../core/ui.js";
import {
  activitySignature, singleLine as wbSingleLine, contextSignature, contextKindLabelKey,
} from "../core/workbench.js";
import { wbFormatTime, wbBadge, wbField } from "./common.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { locale, t } from "../shell/language.js";

function wbEventRow(item) {
  return el("li", {
    className: "ac-wb-row",
    attrs: {
      "data-activity-row": "true",
      "data-kind": item.kind,
      "data-event-id": item.eventId,
      "data-seq": item.seq,
      "data-run-id": item.runId,
    },
  }, [
    el("div", { className: "ac-wb-event" }, [
      el("span", { attrs: { "data-wb-event": "kind", "data-wb-label": t("wbActivityKind") } }, [
        el("strong", { className: "ac-wb-mono", text: item.kind || "—" }),
      ]),
      el("span", { attrs: { "data-wb-event": "time", "data-wb-label": t("wbActivityTime") }, text: wbFormatTime(item.time) }),
      el("span", { attrs: { "data-wb-event": "runId", "data-wb-label": t("wbActivityRun") }, className: "ac-wb-mono", text: item.runId || "—" }),
      el("span", { attrs: { "data-wb-event": "goalVersion", "data-wb-label": t("wbActivityGoal") }, text: item.goalVersion ? `v${item.goalVersion}` : "—" }),
      el("span", { attrs: { "data-wb-event": "seq", "data-wb-label": t("wbActivitySeq") }, className: "ac-wb-mono", text: item.seq || "—" }),
      el("span", { attrs: { "data-wb-event": "payloadRef", "data-wb-label": t("wbActivityPayloadRef") }, className: "ac-wb-mono", text: item.payloadRef || "—" }),
    ]),
  ]);
}

function wbContextKindText(kind) {
  const key = contextKindLabelKey(kind);
  return key ? t(key) : wbSingleLine(kind || "—", 32);
}

function wbContextEvidenceText(summary) {
  const separator = locale === "zh" ? "、" : ", ";
  const breakdown = Object.entries(summary.includedByKind || {})
    .map(([kind, count]) => `${wbContextKindText(kind)} ${count}`)
    .join(separator);
  return t("wbContextEvidenceSummary", {
    included: summary.includedCount,
    omitted: summary.omittedCount,
    sources: summary.summarySourcesCount,
    breakdown: breakdown
      ? t("wbContextEvidenceBreakdown", { breakdown })
      : "",
  });
}

function wbContextTokenText(summary) {
  if (!summary.tokenEstimateKnown) return t("wbContextTokenNotReported");
  return t("wbContextTokenEstimate", {
    value: summary.tokenEstimateValue,
    method: summary.tokenEstimateMethod
      ? t("wbContextTokenMethod", { method: summary.tokenEstimateMethod })
      : "",
  });
}

function wbContextRow(summary) {
  const row = el("li", {
    className: "ac-wb-context-row",
    attrs: {
      "data-context-row": "true",
      "data-manifest-id": summary.manifestId,
      "data-run-id": summary.runId,
      "data-goal-version": summary.goalVersion,
    },
  });
  const tokenText = wbContextTokenText(summary);
  row.append(
    el("div", { className: "ac-wb-context-row-head" }, [
      el("strong", {
        text: t("wbContextHead", {
          manifestId: summary.manifestId,
          goalVersion: summary.goalVersion,
        }),
      }),
      wbBadge(t("wbContextIncludedBadge", { count: summary.includedCount }), "idle"),
      wbBadge(t("wbContextOmittedBadge", { count: summary.omittedCount }), "idle"),
      summary.tokenEstimateKnown
        ? wbBadge(tokenText, "idle", { "data-wb-context-badge": "tokens" })
        : null,
    ].filter(Boolean))
  );
  const grid = el("dl", { className: "ac-wb-grid" });
  grid.append(
    wbField("wbContextManifestId", summary.manifestId, { "data-wb-context": "manifestId" }),
    wbField("wbContextGoal", summary.goalVersion, { "data-wb-context": "goalVersion" }),
    wbField("wbContextRun", summary.runId, { "data-wb-context": "runId" }),
    wbField("wbContextCommand", summary.commandId, { "data-wb-context": "commandId" }),
    wbField("wbContextPlan", summary.planRef, { "data-wb-context": "planRef" }),
    wbField("wbContextP0", summary.p0Digest, { "data-wb-context": "p0Digest" }),
    wbField("wbContextDigest", summary.manifestDigest, { "data-wb-context": "manifestDigest" }),
    wbField("wbContextTokens", tokenText, {
      "data-wb-context": "tokenEstimate",
      "data-token-known": summary.tokenEstimateKnown ? "true" : "false",
      "data-token-value": summary.tokenEstimateValue || "",
      "data-token-method": summary.tokenEstimateMethod || "",
    }),
    wbField("wbContextRenderer", summary.renderer, { "data-wb-context": "renderer" }),
    wbField("wbContextEvidence", wbContextEvidenceText(summary), {
      "data-wb-context": "evidence",
      "data-included-count": String(summary.includedCount),
      "data-omitted-count": String(summary.omittedCount),
      "data-summary-sources-count": String(summary.summarySourcesCount),
    }),
    wbField("wbContextRecorded", wbFormatTime(summary.createdAt), { "data-wb-context": "createdAt" })
  );
  row.append(grid);
  return row;
}

export function createActivityPanels({ getWorkbench, rememberPanel }) {
  function activityRenderSignature(task) {
    const wb = getWorkbench();
    const st = wb.activity;
    const active = st.taskId === task.taskId;
    return JSON.stringify({
      locale: locale,
      taskId: task.taskId,
      status: active ? st.status : "idle",
      error: active ? st.error : "",
      data: active ? activitySignature(st.data) : "",
    });
  }

  function renderWorkbenchActivity(task) {
    const wb = getWorkbench();
    const container = byId("consoleActivity");
    if (!container) return;
    const signature = activityRenderSignature(task);
    if (container.childElementCount && wb.sectionKeys.activity === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const st = wb.activity;
    const active = st.taskId === task.taskId;
    const status = active ? st.status : "idle";
    const data = active ? st.data : null;
    const error = active ? st.error : "";
    const loading = status === "loading" || status === "idle";
    const items = data && Array.isArray(data.items) ? data.items : [];
    const stateName = error ? "error" : loading && !data ? "loading" : items.length ? "ok" : "empty";
    const body = [];
    body.push(
      el("div", { className: "ac-wb-head" }, [
        el("h2", { className: "ac-wb-title", id: "consoleActivityTitle", text: t("wbActivityTitle") }),
        active && data ? wbBadge(t("wbActivityCount", { count: items.length }), "idle") : null,
        el("div", { className: "ac-wb-actions" }, [
          uiButton({
            id: "consoleActivityRefresh",
            label: t("wbActivityRefresh"),
            variant: "ghost",
            size: "sm",
            disabled: loading,
            attrs: { "data-wb-action": "refresh-activity", "data-focus-key": "activity-refresh" },
          }),
        ]),
      ].filter(Boolean)),
      el("p", { className: "ac-wb-hint", id: "consoleActivityNote", text: t("wbActivityNote"), attrs: { title: "Q2 outbox-only" } })
    );
    if (loading && !data) {
      body.push(el("div", { className: "ac-state ac-state-loading", id: "consoleActivityLoading", attrs: { "data-state": "loading" } }, [
        el("p", { className: "ac-state-body", text: t("wbActivityLoading") }),
      ]));
    }
    if (error) {
      body.push(
        el("div", {
          className: "ac-state ac-state-error ac-wb-alert",
          id: "consoleActivityError",
          attrs: { role: "alert", "data-tone": "error", "data-state": "error" },
        }, [
          el("strong", { className: "ac-state-title", text: t("wbActivityError") }),
          el("p", { className: "ac-state-body", text: wbSingleLine(error, 240) }),
          uiButton({
            id: "consoleActivityRetry",
            label: t("wbActivityRetry"),
            variant: "secondary",
            size: "sm",
            attrs: { "data-wb-action": "retry-activity", "data-focus-key": "activity-retry" },
          }),
        ])
      );
    }
    if (data) {
      if (!items.length && !error) {
        body.push(el("div", { className: "ac-state ac-state-empty", id: "consoleActivityEmpty", attrs: { "data-state": "empty" } }, [
          el("p", { className: "ac-state-body", text: t("wbActivityEmpty") }),
        ]));
      }
      if (items.length) {
        const latest = items.slice(0, 5);
        const earlier = items.slice(5);
        const list = el("ul", {
          className: "ac-wb-list ac-activity-list",
          id: "consoleActivityList",
          attrs: { "aria-label": t("wbActivityTitle"), "data-activity-latest": "5" },
        });
        for (const item of latest) list.append(wbEventRow(item));
        body.push(el("h3", { className: "ac-wb-subtitle", text: t("activityLatestSummary") }), list);
        if (earlier.length) {
          const allList = el("ul", {
            className: "ac-wb-list ac-activity-list",
            id: "consoleActivityAllList",
            attrs: { "aria-label": t("wbActivityTitle") },
          });
          for (const item of earlier) allList.append(wbEventRow(item));
          body.push(
            el("details", { className: "ac-disclosure ac-activity-all", id: "consoleActivityAllDetails", attrs: { "data-wb-disclosure": "activity-all" } }, [
              el("summary", { className: "ac-disclosure-summary", id: "consoleActivityAllSummary", text: t("activityShowAll", { count: String(items.length) }) }),
              el("div", { className: "ac-disclosure-body" }, [
                el("p", { className: "ac-wb-hint", text: t("activityShowAllHint") }),
                allList,
              ]),
            ])
          );
        }
      }
      if (data.hasMore) {
        body.push(
          el("p", {
            className: "ac-wb-hint",
            id: "consoleActivityBounded",
            attrs: { "data-wb-has-more": "true" },
            text: t("wbActivityBounded", { count: items.length }),
          })
        );
      }
    }
    container.hidden = false;
    container.dataset.state = stateName;
    container.replaceChildren(...body);
    rememberPanel("activity", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  function contextRenderSignature(task) {
    const wb = getWorkbench();
    const st = wb.context;
    const active = st.taskId === task.taskId;
    return JSON.stringify({
      locale: locale,
      taskId: task.taskId,
      status: active ? st.status : "idle",
      error: active ? st.error : "",
      data: active ? contextSignature(st.data) : "",
    });
  }

  function renderWorkbenchContext(task) {
    const wb = getWorkbench();
    const container = byId("consoleContextAudit");
    if (!container) return;
    const signature = contextRenderSignature(task);
    if (container.childElementCount && wb.sectionKeys.context === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const st = wb.context;
    const active = st.taskId === task.taskId;
    const status = active ? st.status : "idle";
    const data = active ? st.data : null;
    const error = active ? st.error : "";
    const loading = status === "loading" || status === "idle";
    const items = data && Array.isArray(data.items) ? data.items : [];
    const stateName = error ? "error" : loading && !data ? "loading" : items.length ? "ok" : "empty";
    const body = [];
    body.push(
      el("div", { className: "ac-wb-head" }, [
        el("h2", { className: "ac-wb-title", id: "consoleContextAuditTitle", text: t("wbContextTitle") }),
        active && data ? wbBadge(t("wbContextCount", { count: items.length }), "idle") : null,
        el("div", { className: "ac-wb-actions" }, [
          uiButton({
            id: "consoleContextAuditRefresh",
            label: t("wbContextRefresh"),
            variant: "ghost",
            size: "sm",
            disabled: loading,
            attrs: { "data-wb-action": "refresh-context", "data-focus-key": "context-refresh" },
          }),
        ]),
      ].filter(Boolean)),
      el("p", { className: "ac-wb-hint", id: "consoleContextAuditNote", text: t("wbContextNote"), attrs: { title: "Q6 context manifests" } })
    );
    if (loading && !data) {
      body.push(el("div", { className: "ac-state ac-state-loading", id: "consoleContextAuditLoading", attrs: { "data-state": "loading" } }, [
        el("p", { className: "ac-state-body", text: t("wbContextLoading") }),
      ]));
    }
    if (error) {
      body.push(
        el("div", {
          className: "ac-state ac-state-error ac-wb-alert",
          id: "consoleContextAuditError",
          attrs: { role: "alert", "data-tone": "error", "data-state": "error" },
        }, [
          el("strong", { className: "ac-state-title", text: t("wbContextError") }),
          el("p", { className: "ac-state-body", text: t("wbContextErrorText", { message: wbSingleLine(error, 240), hint: t("wbContextErrorHint") }) }),
          uiButton({
            id: "consoleContextAuditRetry",
            label: t("wbContextRetry"),
            variant: "secondary",
            size: "sm",
            attrs: { "data-wb-action": "retry-context", "data-focus-key": "context-retry" },
          }),
        ])
      );
    }
    if (data) {
      if (!items.length && !error) {
        body.push(el("div", { className: "ac-state ac-state-empty", id: "consoleContextAuditEmpty", attrs: { "data-state": "empty" } }, [
          el("p", { className: "ac-state-body", text: t("wbContextEmpty") }),
        ]));
      }
      if (items.length) {
        const latestItems = items.slice(0, 1);
        const earlierItems = items.slice(1);
        body.push(el("p", { className: "ac-wb-hint", id: "consoleContextCountSummary", text: t("contextCountSummary", { count: String(items.length) }) }));
        const list = el("ul", {
          className: "ac-wb-list ac-context-list",
          id: "consoleContextAuditList",
          attrs: { "aria-label": t("wbContextTitle"), "data-context-latest": "1" },
        });
        for (const summary of latestItems) list.append(wbContextRow(summary));
        body.push(el("h3", { className: "ac-wb-subtitle", text: t("contextLatestSummary") }), list);
        if (earlierItems.length) {
          const allList = el("ul", {
            className: "ac-wb-list ac-context-list",
            id: "consoleContextAllList",
            attrs: { "aria-label": t("wbContextTitle") },
          });
          for (const summary of earlierItems) allList.append(wbContextRow(summary));
          body.push(
            el("details", { className: "ac-disclosure ac-context-all", id: "consoleContextAllDetails", attrs: { "data-wb-disclosure": "context-all" } }, [
              el("summary", { className: "ac-disclosure-summary", id: "consoleContextAllSummary", text: t("contextShowAll", { count: String(items.length) }) }),
              el("div", { className: "ac-disclosure-body" }, [
                el("p", { className: "ac-wb-hint", text: t("contextShowAllHint") }),
                allList,
              ]),
            ])
          );
        }
      }
      if (data.hasMore) {
        body.push(
          el("p", {
            className: "ac-wb-hint",
            id: "consoleContextAuditBounded",
            attrs: { "data-wb-has-more": "true" },
            text: t("wbContextBounded", { count: items.length }),
          })
        );
      }
    }
    container.hidden = false;
    container.dataset.state = stateName;
    container.replaceChildren(...body);
    rememberPanel("context", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  return { renderWorkbenchActivity, renderWorkbenchContext };
}
