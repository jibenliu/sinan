/*
 * Stage 3A native workbench screen matrix + wait helpers.
 *
 * Selectors are pinned against clients/web task-135 (native default):
 *   #consoleWorkbenchOverview, #consoleWorkspacePanels, #consoleApprovals,
 *   #consoleActivity, #consoleContextAudit, #consoleHandoff, #consoleLegacyControls
 * Legacy fallback: ?legacy=1 (full legacy cards; no native workbench).
 */

import { urlFor, waitForConsole, waitForLegacy } from "./harness.mjs";
import { isStage6a, openWorkbenchTab, waitWorkbenchReady, openDisclosure } from "./stage6a_nav.mjs";

export const STAGE3A_PROJECT = "P9";

export const STAGE3A_SCREENS = Object.freeze([
  {
    name: "workbench-overview-running",
    state: "overview-running",
    actor: "carol",
    taskKey: "running",
    wait: "workbench-ready",
    capture: "full",
    description:
      "Native workbench overview for RUNNING task: title/phase/goal/run/epoch/node/scenario/creator/updated UTC, derived where/waiting/next advisory, Hold form, legacy controls area (P4/P6/steer), SOP/evidence panels, empty approvals/Q6/handoff states.",
  },
  {
    name: "workbench-approvals-a1",
    state: "approval-a1-pending",
    actor: "carol",
    taskKey: "a1Pending",
    approvalKey: "a1Pending",
    wait: "workbench-approval",
    capture: "full",
    description:
      "A1 CORRECTION pending 0/2 (executable, carol approver): business label, quorum 0/2, expiry countdown, bound facts/digest, choices CORRECT/REPLAN/REQUEST_REVISION/CANCEL from server; no auto-decision.",
  },
  {
    name: "workbench-approvals-a2-partial",
    state: "approval-a2-partial",
    actor: "carol",
    taskKey: "a2Decision",
    approvalKey: "a2Decision",
    wait: "workbench-approval",
    capture: "full",
    description:
      "A2 FINAL partial quorum 1/2 (erin ACCEPT recorded; carol can finish): preview files/diff advisory, decisions list, ACCEPT/RETURN choices from server; no auto-decision.",
  },
  {
    name: "workbench-approval-preview",
    state: "approval-preview-enabled",
    actor: "carol",
    taskKey: "pendingMaker",
    approvalKey: "pendingMaker",
    wait: "workbench-approval",
    capture: "full",
    description:
      "Pending maker-checker FINAL viewed by carol (non-creator): enabled ACCEPT/RETURN, advisory preview (web/index.html diff, summary/digest, bounds) with bound facts; no raw artifact/manifest.",
  },
  {
    name: "workbench-approval-self",
    state: "approval-maker-checker-self",
    actor: "alice",
    taskKey: "pendingMaker",
    approvalKey: "pendingMaker",
    wait: "workbench-approval",
    capture: "full",
    description:
      "Maker-checker self-blocked: creator alice views her own pending FINAL approval; self warning rendered, choices disabled, no POST; preview remains visible.",
  },
  {
    name: "workbench-approval-expired",
    state: "approval-expired",
    actor: "alice",
    taskKey: "finalExpired",
    approvalKey: "finalExpired",
    wait: "workbench-approval",
    capture: "full",
    description:
      "Expired FINAL approval: state EXPIRED, executable=false, non-executable warning/countdown, choices disabled; overview shows Q9 blockedReason APPROVAL_EXPIRED with S70 UNVERIFIED and FAIL gates.",
  },
  {
    name: "workbench-approval-decided",
    state: "approval-decided",
    actor: "carol",
    taskKey: "done",
    approvalKey: "done",
    wait: "workbench-approval",
    capture: "full",
    description:
      "Decided FINAL approval (DONE task, erin ACCEPT): decisions list, no decide buttons, bound digest/refs; overview DONE/S80; evidence eligible; no optimistic or fabricated actions.",
  },
  {
    name: "workbench-hold-gated-done",
    state: "done-hold-gated",
    actor: "carol",
    taskKey: "done",
    wait: "workbench-ready",
    capture: "full",
    description:
      "DONE task (no approval deep link): Hold is unavailable/gated (no enabled Hold or invalid primary), legacy-controls wrapper/label hidden because no legacy control card applies, decided approval listed without auto-selection, empty Q6/handoff, activity preserved; no auto-decision.",
  },
  {
    name: "workbench-blocked-lease",
    state: "blocked-lease-expired",
    actor: "carol",
    taskKey: "blockedLease",
    wait: "workbench-ready",
    capture: "full",
    description:
      "Lease-blocked RUNNING task: overview blockedReason LEASE_EXPIRED with S10 BLOCKED, derived where/waiting/next from server facts, no approvals, panels + legacy controls; honest UNVERIFIED labels.",
  },
  {
    name: "workbench-handoff-context",
    state: "handoff-context-activity",
    actor: "alice",
    taskKey: "handoffQ6",
    wait: "workbench-ready",
    capture: "full",
    description:
      "Handoff/Q6/activity container: real two-run handoff (prior eligible bundle, superseded FINAL, 1 manifest), Q6 manifest summary, 18 Q2 events, new run S40 ACTIVE; full-page view.",
  },
  {
    name: "workbench-empty-unsupported",
    state: "unsupported-sop-empty",
    actor: "carol",
    taskKey: "legacyUnsupported",
    wait: "workbench-ready",
    capture: "full",
    description:
      "Unsupported SOP task: degraded SOP/evidence, empty approvals/Q6/handoff, activity from outbox events, no fake stages/evidence/handoff; legacy controls area retained.",
  },
  {
    name: "workbench-deep-link",
    state: "deep-link-a1-approval",
    actor: "carol",
    taskKey: "a1Decision",
    approvalKey: "a1Decision",
    wait: "workbench-approval",
    capture: "full",
    description:
      "Deep link ?task=task-17&approval=approval-13 opens the native A1 approval detail directly (fresh 0/2, no auto-decision); URL preserved, workspace context matches.",
  },
  {
    name: "workbench-legacy-controls",
    state: "legacy-controls-area",
    actor: "carol",
    taskKey: "running",
    wait: "workbench-ready",
    scrollTo: "#consoleLegacyControls",
    capture: "viewport",
    description:
      "Legacy controls area in native workspace: labeled wrapper with P4 task control, P6 takeover and steer cards; migrated legacy read cards remain hidden.",
  },
  {
    name: "section-activity",
    state: "activity-section",
    actor: "alice",
    taskKey: "handoffQ6",
    wait: "workbench-ready",
    scrollTo: "#consoleActivity",
    capture: "viewport",
    description:
      "Activity section (Q2): event rows with kind, UTC time, runId, goalVersion, seq, payloadRef; explicit outbox-only note (tool-call/payload details unavailable); bounded refresh/empty/error handling.",
  },
  {
    name: "section-context-audit",
    state: "context-audit-section",
    actor: "alice",
    taskKey: "handoffQ6",
    wait: "workbench-ready",
    scrollTo: "#consoleContextAudit",
    capture: "viewport",
    description:
      "Context audit section (Q6): manifest summary rows (run/command/plan/p0/manifest digest, renderer, token estimate, included/omitted counts, createdAt); explicit note that full render preview and context control are not implemented; read-only.",
  },
  {
    name: "section-handoff",
    state: "handoff-section",
    actor: "alice",
    taskKey: "handoffQ6",
    wait: "workbench-ready",
    scrollTo: "#consoleHandoff",
    capture: "viewport",
    description:
      "Handoff section: from/to run/epoch/goal, prior bundle eligibility/assertions, prior approvals and manifest digests, instructions, unresolved effects, advisory note, truncated indicator.",
  },
  {
    name: "legacy-full-fallback",
    state: "legacy-full-fallback",
    actor: "alice",
    taskKey: "pendingMaker",
    approvalKey: "pendingMaker",
    legacy: true,
    wait: "legacy",
    capture: "full",
    description:
      "?legacy=1 full legacy fallback: legacy task/approval/log/handoff/context cards and legacy control cards, preview/choices; no native workbench; no auto-decision.",
  },
  {
    name: "workbench-approval-error",
    state: "approval-detail-503-error",
    actor: "carol",
    taskKey: "staleDecision",
    approvalKey: "staleDecision",
    wait: "approval-error",
    prepare: "approval-error",
    expectedHttpStatuses: [503],
    capture: "full",
    description:
      "Approval detail GET 503: bounded native error + Retry, no fabricated approval/choices, no auto-decision; expected simulated 503 whitelisted per screen; the single task-19 approval row remains listed from task detail (no fabricated detail/choices).",
  },
]);

export function stage3aScreenQuery(screen, state) {
  const query = { project: screen.project || STAGE3A_PROJECT };
  if (screen.legacy) query.legacy = true;
  if (screen.taskKey) {
    const task = state.tasks[screen.taskKey];
    if (!task) throw new Error(`stage3a fixture task missing: ${screen.taskKey}`);
    query.task = task.taskId;
  }
  if (screen.approvalKey) {
    const task = state.tasks[screen.approvalKey];
    if (!task || !task.approvalId) {
      throw new Error(`stage3a fixture approval missing: ${screen.approvalKey}`);
    }
    query.approval = task.approvalId;
  }
  return query;
}

export async function installStage3aApprovalErrorRoute(page) {
  await page.route("**/api/v1/approvals/*", (route) =>
    route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({
        code: "UNAVAILABLE",
        message: "Approval temporarily unavailable (simulated)",
      }),
    })
  );
}

// Stage 6A: which workbench tab shows each Stage 3A screen's primary content.
// Keep the full screen matrix covered across the 4 tabs; approval preview/review
// note are collapsed by default in 6A (disclosure coverage moves to Stage 6A
// L01/X01 + S6A-A02; Stage 3A B* assertions still read the retained DOM IDs).
const STAGE3A_SCREEN_TABS = {
  "workbench-overview-running": "overview",
  "workbench-approvals-a1": "approvals",
  "workbench-approvals-a2-partial": "approvals",
  "workbench-approval-preview": "approvals",
  "workbench-approval-self": "approvals",
  "workbench-approval-expired": "approvals",
  "workbench-approval-decided": "approvals",
  "workbench-hold-gated-done": "goal",
  "workbench-blocked-lease": "overview",
  "workbench-handoff-context": "overview",
  "workbench-empty-unsupported": "overview",
  "workbench-deep-link": "approvals",
  "workbench-legacy-controls": "goal",
  "section-activity": "evidence",
  "section-context-audit": "evidence",
  "section-handoff": "overview",
  "legacy-full-fallback": null,
  "workbench-approval-error": "approvals",
};

export function stage3aTabForScreen(screen) {
  const name = screen.name || "";
  if (STAGE3A_SCREEN_TABS[name] !== undefined) return STAGE3A_SCREEN_TABS[name];
  if (screen.legacy) return null;
  // Inline check screens: interaction-only screens (hold / P4 legacy cards /
  // retention / IME / Escape) live in Goal & Controls; activity/Q6 in Evidence;
  // row-select in Approvals; handoffQ6 handoff checks in Overview.
  if (/hold|controls|revise|escape|ime/i.test(name)) return "goal";
  if (/activity|context/i.test(name)) return "evidence";
  if (/rowselect/i.test(name)) return "approvals";
  if (screen.scrollTo) {
    if (/consoleActivity|consoleContextAudit/.test(screen.scrollTo)) return "evidence";
    if (/consoleHandoff/.test(screen.scrollTo)) return "overview";
    return "goal";
  }
  if (screen.wait === "workbench-approval" || screen.wait === "approval-error" || screen.approvalKey) return "approvals";
  if (screen.taskKey === "handoffQ6" || /handoff|b14/i.test(name)) return "overview";
  if (/overview|blocked|empty/i.test(name)) return "overview";
  return "goal";
}

export function stage3aNeedsHandoff(screen) {
  const name = screen.name || "";
  if (screen.legacy) return false;
  if (STAGE3A_SCREEN_TABS[name] !== undefined) return name === "workbench-handoff-context" || name === "section-handoff";
  // Handoff-focused screens (including handoffQ6 inline checks such as b14-zh /
  // b14-missing) open the Overview handoff disclosure; activity/context/error/
  // empty/hold/IME/row-select screens must stay on their own tab.
  if (/hold|controls|revise|escape|activity|context|error|empty|ime|rowselect/i.test(name)) return false;
  // Only handoff-focused screens expand the Overview handoff disclosure. B14's
  // other inline pages (b14-done / b14-queued / b14-<approval> / b14-mc-*) are
  // Overview-no-handoff or Approvals pages: on 6A the handoff disclosure is hidden
  // when a task has no handoff, so expanding it there would wait forever.
  return /handoff/i.test(name) || /b14-(?:zh|missing)\b/i.test(name) || /consoleHandoff/.test(screen.scrollTo || "");
}

export async function gotoStage3aScreen(page, screen, state, { lang = "en", theme = "light", scroll = true } = {}) {
  if (screen.prepare === "approval-error") await installStage3aApprovalErrorRoute(page);
  await page.goto(
    urlFor(state, {
      ...stage3aScreenQuery(screen, state),
      lang,
      theme,
    }),
    { waitUntil: "domcontentloaded" }
  );
  if (screen.legacy) await waitForLegacy(page);
  await waitForStage3aScreen(page, screen, state);
  if (!screen.legacy && (await isStage6a(page))) {
    const tab = stage3aTabForScreen(screen);
    if (tab) await openWorkbenchTab(page, tab);
    if (stage3aNeedsHandoff(screen)) {
      await openWorkbenchTab(page, "overview", { settle: 200 });
      await openDisclosure(page, "handoff").catch(() => {});
    }
  }
  if (scroll && screen.scrollTo) {
    // Stage 3B retires legacy control cards from the native default; section
    // screens targeting the hidden legacy wrapper simply skip scrolling.
    const loc = page.locator(screen.scrollTo).first();
    if ((await loc.count()) && (await loc.isVisible().catch(() => false))) {
      await loc.scrollIntoViewIfNeeded({ timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(250);
    }
  }
}

async function waitUntil(page, fn, arg, { timeout = 25000, label = "condition" } = {}) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate(fn, arg);
      if (last === true || (last && last.ready === true)) return last;
    } catch (error) {
      last = { error: String(error) };
    }
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
  throw new Error(`stage3a screen wait failed (${label}): ${JSON.stringify(last)}`);
}

function visibleExpr() {
  return `
    const visible = (el) => Boolean(
      el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" &&
      getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0
    );
  `;
}

export async function waitForStage3aScreen(page, screen, state) {
  const expectedApproval = screen.approvalKey
    ? state.tasks[screen.approvalKey].approvalId
    : null;
  if (screen.wait === "legacy") {
    await waitForLegacy(page);
    await waitUntil(
      page,
      ({ approvalId }) => {
        const visible = (el) =>
          Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        const card = document.querySelector("#legacyApprovalSection");
        const native = document.querySelector("#consoleWorkbenchOverview");
        const text = (card && card.innerText) || "";
        const buttons = Array.from(document.querySelectorAll("#legacyApprovalSection button")).map((b) => (b.innerText || "").trim());
        return {
          ready: Boolean(
            visible(card) &&
              (!approvalId || (text.includes(approvalId) && buttons.length > 0)) &&
              !visible(native)
          ),
          approvalVisible: visible(card),
          buttons,
          nativeVisible: visible(native),
        };
      },
      { approvalId: expectedApproval },
      { label: "legacy full fallback", timeout: 25000 }
    );
    return;
  }
  if (screen.wait === "approval-error") {
    if (await isStage6a(page)) {
      await waitWorkbenchReady(page);
      await openWorkbenchTab(page, "approvals");
      await waitUntil(
        page,
        () => {
          const visible = (el) => Boolean(el && el.getClientRects().length > 0 && !el.closest("[hidden]:not([data-tab-panel])"));
          const err = document.querySelector("#consoleApprovalDetailError");
          const retry = document.querySelector("#consoleApprovalDetailRetry") || document.querySelector('#consoleApprovalDetailError [data-wb-action="retry-approval"]');
          return {
            ready: Boolean(visible(err) && retry && visible(retry) && (err.innerText || "").trim().length > 8),
            errText: (err && err.innerText) || "",
          };
        },
        null,
        { label: "approval error + retry", timeout: 25000 }
      );
      return;
    }
    await waitUntil(
      page,
      ({ approvalId }) => {
        const visible = (el) =>
          Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        const err = document.querySelector("#consoleApprovalDetailError");
        const retry =
          document.querySelector("#consoleApprovalDetailRetry") ||
          document.querySelector('#consoleApprovalDetailError [data-wb-action="retry-approval"]');
        const detail = document.querySelector("#consoleApprovalDetail");
        return {
          ready: Boolean(visible(err) && retry && visible(retry) && (err.innerText || "").trim().length > 8),
          detailVisible: visible(detail),
          errText: (err && err.innerText) || "",
        };
      },
      { approvalId: expectedApproval },
      { label: "approval error + retry", timeout: 25000 }
    );
    return;
  }
  // Stage 6A: tabs replace the all-sections-visible stack. Wait for the active
  // workspace overview + loaded SOP/evidence/activity/context/derived cards;
  // sections in other tabs are present in the DOM and read on demand.
  if (await isStage6a(page)) {
    await waitWorkbenchReady(page);
    await waitUntil(
      page,
      () => {
        const q = (s) => document.querySelector(s);
        const textOf = (s) => (q(s)?.textContent || "").trim();
        const title = q("#consoleWorkspaceTitle");
        const overview = q("#consoleWorkbenchOverview");
        const sop = q("#consoleSopPanel");
        const evidence = q("#consoleEvidencePanel");
        const activity = q("#consoleActivity");
        const context = q("#consoleContextAudit");
        const approvals = q("#consoleApprovals");
        const legacyReadVisible = ["#legacyTaskSection", "#legacyApprovalSection", "#legacyLogSection", "#handoffCard", "#contextAuditCard"].some((id) => {
          const el = q(id);
          return Boolean(el && el.getClientRects().length > 0 && !el.closest("[hidden]"));
        });
        const loading = [...document.querySelectorAll("#consoleView [data-state='loading'], #consoleWorkspaceLoading")].filter((el) => el.getClientRects().length > 0).length;
        const derived = ["#consoleWorkbenchWhereNow", "#consoleWorkbenchWaitingFor", "#consoleWorkbenchNextStep"].every((sel) => textOf(sel).length > 0);
        return {
          ready: Boolean(
            title && (title.textContent || "").trim().length > 0 &&
              overview && approvals &&
              derived &&
              (sop?.getAttribute("data-sop-state") || "").length > 0 &&
              (evidence?.getAttribute("data-evidence-state") || "").length > 0 &&
              ["ok", "empty", "error"].includes(activity?.getAttribute("data-state") || "") &&
              ["ok", "empty", "error"].includes(context?.getAttribute("data-state") || "") &&
              !legacyReadVisible && loading === 0
          ),
          title: title ? (title.textContent || "").trim() : "",
          derived,
          sopState: sop?.getAttribute("data-sop-state") || "",
          evState: evidence?.getAttribute("data-evidence-state") || "",
          activityState: activity?.getAttribute("data-state") || "",
          contextState: context?.getAttribute("data-state") || "",
          loading,
        };
      },
      null,
      { label: "stage6a workspace ready", timeout: 25000 }
    );
    if (expectedApproval) {
      await openWorkbenchTab(page, "approvals");
      await waitUntil(
        page,
        ({ approvalId }) => {
          const visible = (el) => Boolean(el && el.getClientRects().length > 0 && !el.closest("[hidden]:not([data-tab-panel])"));
          const detail = document.querySelector("#consoleApprovalDetail");
          const detailId = detail?.getAttribute("data-approval-id") || "";
          const loading = document.querySelector("#consoleApprovalDetailLoading");
          const err = document.querySelector("#consoleApprovalDetailError");
          const preview = document.querySelector("#consoleApprovalPreview");
          const previewState = preview?.getAttribute("data-preview-state") || "";
          const choices = document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]').length;
          const previewReady = !preview || previewState === "" || ["none", "ok", "malformed"].includes(previewState);
          // Stage 8: non-decidable PENDING approvals render a plain blocked
          // reason instead of disabled choice buttons (self/already-decided).
          const canDecide = detail?.getAttribute("data-can-decide") || "";
          return {
            ready: Boolean(visible(detail) && detailId === approvalId && !visible(loading) && !visible(err) && previewReady && (choices > 0 || canDecide === "false" || !["PENDING"].includes(detail?.getAttribute("data-state") || ""))),
            detailId,
            state: detail?.getAttribute("data-state") || "",
            choices,
            canDecide,
            previewState,
          };
        },
        { approvalId: expectedApproval },
        { label: `approval detail ${expectedApproval}`, timeout: 25000 }
      );
    }
    return;
  }

  // Native workbench readiness: overview/derived + SOP/evidence + activity/Q6
  // settled + legacy read cards hidden + legacy controls area present.
  await waitUntil(
    page,
    () => {
      const visible = (el) => Boolean(
        el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" &&
        getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0
      );
      const q = (sel) => document.querySelector(sel);
      const title = q("#consoleWorkspaceTitle");
      const overview = q("#consoleWorkbenchOverview");
      const overviewTitle = q("#consoleWorkbenchOverviewTitle");
      const approvals = q("#consoleApprovals");
      const activity = q("#consoleActivity");
      const context = q("#consoleContextAudit");
      const panels = q("#consoleWorkspacePanels");
      const sop = q("#consoleSopPanel");
      const evidence = q("#consoleEvidencePanel");
      const legacyReadIds = ["#legacyTaskSection", "#legacyApprovalSection", "#legacyLogSection", "#handoffCard", "#contextAuditCard"];
      const legacyReadVisible = legacyReadIds.some((id) => visible(q(id)));
      const controlsLabel = q("#consoleLegacyControlsLabel");
      const controlsWrapper = q("#consoleLegacyControls");
      const controlsArea = visible(controlsLabel) || visible(controlsWrapper);
      const controlsSettled = controlsArea || Boolean(controlsWrapper && controlsWrapper.hidden && controlsWrapper.getAttribute("data-empty") === "true");
      const activityState = activity?.getAttribute("data-state") || "";
      const contextState = context?.getAttribute("data-state") || "";
      const sopState = sop?.getAttribute("data-sop-state") || "";
      const evState = evidence?.getAttribute("data-evidence-state") || "";
      const loading = Array.from(document.querySelectorAll("#consoleView [data-state='loading'], #consoleWorkspaceLoading")).filter(visible).length;
      const overviewDerived = ["#consoleWorkbenchWhereNow", "#consoleWorkbenchWaitingFor", "#consoleWorkbenchNextStep"].every((sel) => {
        const el = q(sel);
        return Boolean(el && (el.textContent || "").trim().length > 0);
      });
      return {
        ready: Boolean(
          title && (title.textContent || "").trim().length > 0 &&
            visible(overview) && overviewTitle && (overviewTitle.textContent || "").trim().length > 0 &&
            overviewDerived &&
            visible(approvals) &&
            visible(panels) &&
            sopState.length > 0 && evState.length > 0 &&
            ["ok", "empty", "error"].includes(activityState) &&
            ["ok", "empty", "error"].includes(contextState) &&
            !legacyReadVisible &&
            controlsSettled &&
            loading === 0
        ),
        title: title ? (title.textContent || "").trim() : "",
        overviewVisible: visible(overview),
        approvalsVisible: visible(approvals),
        panelsVisible: visible(panels),
        sopState,
        evState,
        activityState,
        contextState,
        legacyReadVisible,
        controlsArea,
        controlsSettled,
        legacyReadIds: legacyReadIds.filter((id) => visible(q(id))),
      };
    },
    null,
    { label: "native workbench ready", timeout: 30000 }
  );
  if (screen.wait === "workbench-approval") {
    await waitUntil(
      page,
      ({ approvalId }) => {
        const visible = (el) => Boolean(
          el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" &&
          getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0
        );
        const q = (sel) => document.querySelector(sel);
        const detail = q("#consoleApprovalDetail");
        const detailId = detail?.getAttribute("data-approval-id") || "";
        const loading = q("#consoleApprovalDetailLoading");
        const err = q("#consoleApprovalDetailError");
        const preview = q("#consoleApprovalPreview");
        const previewState = preview?.getAttribute("data-preview-state") || "";
        const choices = document.querySelectorAll('#consoleApprovalChoices [data-wb-action="decide"]').length;
        const previewReady = !preview || previewState === "" || ["none", "ok", "malformed"].includes(previewState);
        // Stage 8: non-decidable PENDING approvals render a plain blocked
        // reason instead of disabled choice buttons (self/already-decided).
        const canDecide = detail?.getAttribute("data-can-decide") || "";
        return {
          ready: Boolean(
            visible(detail) &&
              detailId === approvalId &&
              !visible(loading) &&
              !visible(err) &&
              previewReady &&
              (choices > 0 || canDecide === "false" || !["PENDING"].includes(detail?.getAttribute("data-state") || ""))
          ),
          detailId,
          state: detail?.getAttribute("data-state") || "",
          executable: detail?.getAttribute("data-executable") || "",
          canDecide,
          choices,
          previewState,
          loading: visible(loading),
          error: visible(err),
        };
      },
      { approvalId: expectedApproval },
      { label: `approval detail ${expectedApproval}`, timeout: 25000 }
    );
  }
}

export async function stage3aApi(page, path) {
  return page.evaluate(
    async (target) => {
      const response = await fetch(target, { headers: { Accept: "application/json" }, cache: "no-store" });
      let body = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      return { status: response.status, body };
    },
    path
  );
}

export async function taskDetailFromApi(page, taskId, actor = "carol") {
  return stage3aApi(page, `/api/v1/tasks/${encodeURIComponent(taskId)}`);
}

export async function approvalFromApi(page, approvalId) {
  return stage3aApi(page, `/api/v1/approvals/${encodeURIComponent(approvalId)}`);
}

export async function eventsFromApi(page, taskId, limit = 100) {
  return stage3aApi(page, `/api/v1/tasks/${encodeURIComponent(taskId)}/events?limit=${limit}`);
}

export async function contextManifestsFromApi(page, taskId, query = "") {
  return stage3aApi(page, `/api/v1/tasks/${encodeURIComponent(taskId)}/context-manifests${query}`);
}

export { waitForConsole, waitForLegacy };
