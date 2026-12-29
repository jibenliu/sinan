import { WORKBENCH_TABS, tabForSectionTarget } from "../core/control.js";
import { byId } from "../core/dom.js";
import { normalizeTab, tabUrlValue } from "../core/ui.js";
import { wbHandoffSummaryInfo } from "../panels/overview.js";
import { t } from "./language.js";
import { currentUrlParts, sanitizeUrlParams, replaceUrl, buildUrl } from "./url.js";

function focusTabHeading(tab) {
  const heading = byId(`consoleTabHeading-${normalizeTab(tab)}`);
  if (heading && typeof heading.focus === "function") {
    try {
      heading.focus({ preventScroll: true });
      heading.scrollIntoView({ block: "start", inline: "nearest" });
    } catch {
      // Best-effort focus.
    }
  }
}

export function createWorkspaceTabs({
  readWorkspace, workbenchTask, getWorkbench, activateWorkspaceTab, loadWorkbenchActivity,
  loadWorkbenchContextAudit, wbApprovalEntries, selectWorkbenchApproval,
}) {
  function handleOverviewAction(action) {
    if (action === "review-approval") {
      setWorkspaceTab("approvals", { focusHeading: true, userInitiated: true, updateUrl: true });
      maybeSelectDefaultApproval();
      return;
    }
    if (action === "guide") {
      focusWorkbenchSection("consoleSteer");
      const input = byId("consoleSteerInput");
      if (input && typeof input.focus === "function") {
        try {
          input.focus({ preventScroll: true });
        } catch {
          // The section heading already has focus.
        }
      }
      return;
    }
    if (action === "revise-goal") {
      setWorkspaceTab("goal", { focusHeading: true, userInitiated: true, updateUrl: true });
      return;
    }
    if (action === "open-evidence") {
      setWorkspaceTab("evidence", { focusHeading: true, userInitiated: true, updateUrl: true });
    }
  }

  /* --------------------------------------------------------- Workbench tabs */

  function currentWorkspaceTab() {
    const state = readWorkspace();
    return normalizeTab(state.workspaceTab);
  }

  function workspaceTabsValid() {
    const state = readWorkspace();
    return Boolean(
      workbenchTask() &&
        state.workspace &&
        !state.workspace.invalid &&
        !state.workspace.error &&
        !state.createMode
    );
  }

  function applyWorkspaceTabDom({ focusHeading = false } = {}) {
    const tabsHost = byId("consoleWorkspaceTabs");
    if (!tabsHost) return;
    const active = currentWorkspaceTab();
    for (const button of tabsHost.querySelectorAll('[role="tab"][data-tab]')) {
      const isActive = button.getAttribute("data-tab") === active;
      button.setAttribute("aria-selected", isActive ? "true" : "false");
      button.setAttribute("tabindex", isActive ? "0" : "-1");
      button.dataset.active = isActive ? "true" : "false";
    }
    for (const tab of WORKBENCH_TABS) {
      const panel = byId(tab.panelId);
      if (panel) panel.hidden = tab.id !== active;
    }
    if (focusHeading) focusTabHeading(active);
  }

  function updateWorkspaceTabs(valid) {
    const tabsHost = byId("consoleWorkspaceTabs");
    if (!tabsHost) return;
    tabsHost.hidden = !valid;
    if (!valid) {
      for (const tab of WORKBENCH_TABS) {
        const panel = byId(tab.panelId);
        if (panel) panel.hidden = true;
      }
      return;
    }
    // Refresh localized labels after language switches.
    for (const tab of WORKBENCH_TABS) {
      const button = byId(`consoleTab-${tab.id}`);
      if (button) button.textContent = t(tab.labelKey);
      const heading = byId(tab.headingId);
      if (heading) heading.textContent = t(tab.labelKey);
    }
    applyWorkspaceTabDom({ focusHeading: false });
  }

  function updateWorkspaceTabUrl() {
    const state = readWorkspace();
    if (!state.workspace) return;
    const value = tabUrlValue(currentWorkspaceTab());
    const { pathname, params, hash } = currentUrlParts();
    if (value) params.set("tab", value);
    else params.delete("tab");
    sanitizeUrlParams(params);
    replaceUrl(buildUrl(params, pathname, hash));
  }

  function setWorkspaceTab(rawTab, { focusHeading = true, updateUrl = true, userInitiated = false } = {}) {
    const wb = getWorkbench();
    const next = normalizeTab(rawTab);
    activateWorkspaceTab(next);
    applyWorkspaceTabDom({ focusHeading: focusHeading && userInitiated });
    if (updateUrl) updateWorkspaceTabUrl();
    if (next === "approvals") maybeSelectDefaultApproval();
    if (next === "evidence") {
      // Evidence & SOP renderers load their own read-only panels on demand.
      const task = workbenchTask();
      if (task) {
        if (!wb.activity.taskId || wb.activity.taskId !== task.taskId) {
          void loadWorkbenchActivity();
        }
        if (!wb.context.taskId || wb.context.taskId !== task.taskId) {
          void loadWorkbenchContextAudit();
        }
      }
    }
    return next;
  }

  function onStage6DisclosureToggle(event) {
    const wb = getWorkbench();
    const target = event.target;
    if (!target || !target.matches || !target.matches("details[data-wb-disclosure]")) return;
    const key = target.getAttribute("data-wb-disclosure");
    if (!key) return;
    const approvalId = target.getAttribute("data-approval-id") || "";
    const stateKey = approvalId ? `${approvalId}:${key}` : key;
    if (!wb.disclosures || typeof wb.disclosures !== "object") wb.disclosures = {};
    wb.disclosures[stateKey] = Boolean(target.open);
  }

  function focusWorkbenchSection(target) {
    const mapping = tabForSectionTarget(target);
    const tab = normalizeTab(mapping.tab);
    activateWorkspaceTab(tab);
    applyWorkspaceTabDom({ focusHeading: false });
    updateWorkspaceTabUrl();
    if (mapping.disclosure === "handoff") {
      // Stage 16: handoff now sits inside Overview Technical details; open that
      // ancestor first so the palette target/section scroll remains reachable.
      const technicalDetails = byId("consoleOverviewTechnicalDetails");
      if (technicalDetails) technicalDetails.open = true;
      const details = byId("consoleOverviewHandoffDetails");
      if (details) {
        if (details.hidden) {
          const info = wbHandoffSummaryInfo(workbenchTask());
          const summary = byId("consoleOverviewHandoffSummary");
          if (summary) summary.textContent = `${t("wbHandoffTitle")} — ${info.text}`;
          details.hidden = false;
        }
        details.open = true;
      }
    }
    if (tab === "approvals") maybeSelectDefaultApproval();
    const targetEl = byId(target);
    let visible = Boolean(targetEl);
    if (targetEl) {
      try {
        if (targetEl.hidden || (targetEl.closest && targetEl.closest("[hidden]"))) visible = false;
        const style = window.getComputedStyle(targetEl);
        if (style.display === "none" || style.visibility === "hidden") visible = false;
      } catch {
        // Best-effort visibility check.
      }
    }
    if (!visible) {
      focusTabHeading(tab);
      return false;
    }
    try {
      targetEl.scrollIntoView({ block: "start", inline: "nearest" });
    } catch {
      // Ignore scroll failures in minimal DOM shims.
    }
    const headingIds = {
      consoleWorkbenchOverview: "consoleWorkbenchOverviewTitle",
      consoleApprovals: "consoleTabHeading-approvals",
      consoleHandoff: "consoleHandoffTitle",
      consoleActivity: "consoleActivityTitle",
      consoleContextAudit: "consoleContextAuditTitle",
      consoleGoalRevision: "consoleGoalRevisionTitle",
      consoleControls: "consoleControlsTitle",
      consoleSteer: "consoleSteerTitle",
      consoleTakeover: "consoleTakeoverTitle",
    };
    let heading = headingIds[target] ? byId(headingIds[target]) : null;
    if (!heading && targetEl) heading = targetEl.querySelector("h2, h3, [data-section-heading]") || targetEl;
    if (heading && heading !== targetEl && !heading.hasAttribute("tabindex")) heading.setAttribute("tabindex", "-1");
    if (heading && typeof heading.focus === "function") {
      try {
        heading.focus({ preventScroll: true });
      } catch {
        // Best-effort focus.
      }
    }
    return true;
  }

  /** Default selected pending approval for Approvals (never auto-decides). */
  function maybeSelectDefaultApproval() {
    const state = readWorkspace();
    const wb = getWorkbench();
    const task = workbenchTask();
    if (!task || currentWorkspaceTab() !== "approvals") return;
    if (wb.approvalLoading || wb.approvalSelectError) return;
    if (wb.selectedApprovalId || state.currentApproval) return;
    if (wb.decision.inFlight) return;
    const entries = wbApprovalEntries(task, Date.now());
    const pending = entries.filter(
      ({ gov }) => gov.effectiveState === "PENDING" && gov.remaining > 0 && gov.executable !== false
    );
    if (!pending.length) return;
    const candidate = pending.find(({ gov }) => gov.canDecide) || pending[0];
    if (!candidate) return;
    void selectWorkbenchApproval(candidate.gov.approvalId);
  }

  return {
    onStage6DisclosureToggle, handleOverviewAction, currentWorkspaceTab,
    updateWorkspaceTabs, maybeSelectDefaultApproval, setWorkspaceTab, focusWorkbenchSection,
    applyWorkspaceTabDom,
  };
}
