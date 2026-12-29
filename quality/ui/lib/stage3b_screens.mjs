/*
 * Stage 3B screenshot / audit screen matrix + navigation helpers.
 * Contract pinned with web-dev (task-140): native P3 #consoleGoalRevision,
 * P4 #consoleControls, steer #consoleSteer, P6 #consoleTakeover; legacy
 * controls hidden in native default and restored via toggle / ?legacy=1.
 */
import { urlFor } from "./harness.mjs";
import { isStage6a, openWorkbenchTab, waitWorkbenchReady } from "./stage6a_nav.mjs";

export const STAGE3B_SCREENS = [
  {
    name: "goal-holding-editor",
    actor: "alice",
    taskKey: "p3Holding",
    wait: "workbench-ready",
    capture: "full",
    description:
      "P3 native goal revision on HOLDING task (goal v2 clause objects, REPLAN history): current goal summary, structured allow/deny/acceptance/source editor, reason, version diff, collapsed JSON drawer, preflight, submit; no auto-submit.",
  },
  {
    name: "goal-waiting-pending",
    actor: "alice",
    taskKey: "p3Waiting",
    wait: "workbench-approval",
    approvalKey: "p3Waiting",
    capture: "full",
    description:
      "P3 native goal revision on WAITING_DECISION task (goal v2 + pending A1 CORRECTION 0/2): context warning for pending A1, editor/diff/preflight; approval detail and choices remain visible; no auto-decision/P3 submit.",
  },
  {
    name: "goal-diff-json",
    actor: "alice",
    taskKey: "p3Holding",
    wait: "workbench-ready",
    capture: "full",
    prepare: "goal-diff-json",
    description:
      "P3 draft with edited instruction/clause and open JSON drawer: structured version diff vs current goal (instruction/allow/acceptance/sourceRefs), JSON drawer expanded showing lossless goal, preflight ready to submit; no POST until submit.",
  },
  {
    name: "goal-error",
    actor: "alice",
    taskKey: "p3Revision",
    wait: "workbench-ready",
    capture: "full",
    prepare: "goal-error",
    description:
      "P3 submit error retention: simulated 409 REV_CONFLICT on POST /goals; alert with code, draft/reason preserved, no optimistic version/phase, no auto-retry; REQUEST_REVISION context.",
  },
  {
    name: "controls-running",
    actor: "carol",
    taskKey: "p4Running",
    wait: "workbench-ready",
    capture: "full",
    description:
      "P4 native controls on RUNNING task: Stop/Cancel/Replan buttons with eligibility, steer available, confirmation closed; legacy control cards hidden in native default.",
  },
  {
    name: "controls-confirm-stop",
    actor: "carol",
    taskKey: "p4Running",
    wait: "workbench-ready",
    capture: "full",
    prepare: "control-confirm-stop",
    description:
      "P4 Request stop confirmation dialog open (reason editable, confirm/cancel); nothing sent on open.",
  },
  {
    name: "controls-degraded",
    actor: "carol",
    taskKey: "p4Degraded",
    wait: "workbench-ready",
    capture: "full",
    description:
      "P4 degraded STOPPING task: latest CANCEL_RUN UNSUPPORTED receipt with honest copy ('not cancelled'), retry controls offered (retry stop/cancel) and confirmation closed; no optimistic CANCELLED.",
  },
  {
    name: "controls-error",
    actor: "carol",
    taskKey: "p4ReplanHolding",
    wait: "workbench-ready",
    capture: "full",
    prepare: "control-error",
    description:
      "P4 replan error retention: simulated 409 INVALID_TASK_STATE on confirmed replan; alert with code, confirmation/context retained or safely reset, no optimistic phase change.",
  },
  {
    name: "steer-running",
    actor: "carol",
    taskKey: "steerRunning",
    wait: "workbench-ready",
    capture: "full",
    description:
      "Native steer on RUNNING task: textarea with char count, validation, soft-guidance note, send button enabled, legacy steer card hidden.",
  },
  {
    name: "steer-correcting",
    actor: "carol",
    taskKey: "steerCorrecting",
    wait: "workbench-ready",
    capture: "full",
    description:
      "Native steer on CORRECTING task: enabled with run/epoch, guidance note, character counter; no auto-send.",
  },
  {
    name: "takeover-holding-confirm",
    actor: "alice",
    taskKey: "p6Holding",
    wait: "workbench-ready",
    capture: "full",
    prepare: "takeover-confirm",
    description:
      "P6 native takeover on HOLDING task: same-node default, reason required, confirmation with checkbox + explicit confirm; nothing sent on open.",
  },
  {
    name: "takeover-cross-confirm",
    actor: "alice",
    taskKey: "p6Waiting",
    wait: "workbench-approval",
    approvalKey: "p6Waiting",
    capture: "full",
    prepare: "takeover-cross-confirm",
    description:
      "P6 native cross-node takeover confirm on WAITING_DECISION task: target select lists online N11 (offline N3 disabled), same-node option, reason, confirmation; nothing sent before confirm.",
  },
  {
    name: "takeover-progress",
    actor: "alice",
    taskKey: "p6Progress",
    wait: "workbench-ready",
    capture: "full",
    description:
      "P6 takeover progress for real cross-node EXPORT_PENDING takeover: state, source/target node, runs, export command, honest pending copy; no completion implied.",
  },
  {
    name: "fallback-legacy",
    actor: "carol",
    taskKey: "p4Running",
    wait: "legacy",
    capture: "full",
    legacy: true,
    description:
      "?legacy=1 full legacy fallback on RUNNING task: legacy controls (P3/P4/P6/steer) visible and functional; native workbench absent (retirement fallback).",
  },
  {
    name: "section-goal",
    actor: "alice",
    taskKey: "p3Holding",
    wait: "workbench-ready",
    capture: "viewport",
    scrollTo: "#consoleGoalRevision",
    description: "Viewport section capture of native goal revision area.",
  },
  {
    name: "section-controls",
    actor: "carol",
    taskKey: "p4Running",
    wait: "workbench-ready",
    capture: "viewport",
    scrollTo: "#consoleControls",
    description: "Viewport section capture of native P4 controls area.",
  },
  {
    name: "section-steer",
    actor: "carol",
    taskKey: "steerRunning",
    wait: "workbench-ready",
    capture: "viewport",
    scrollTo: "#consoleSteer",
    description: "Viewport section capture of native steer area.",
  },
  {
    name: "section-takeover",
    actor: "alice",
    taskKey: "p6Holding",
    wait: "workbench-ready",
    capture: "viewport",
    scrollTo: "#consoleTakeover",
    description: "Viewport section capture of native takeover area.",
  },
];

export function stage3bScreenQuery(screen, state) {
  const query = { project: "P9" };
  if (screen.legacy) query.legacy = "1";
  if (screen.taskKey && state.tasks[screen.taskKey]) {
    query.task = state.tasks[screen.taskKey].taskId;
  }
  if (screen.approvalKey && state.tasks[screen.approvalKey]?.approvalId) {
    query.approval = state.tasks[screen.approvalKey].approvalId;
  }
  return query;
}

export function stage3bScreenUrl(screen, state, { lang = "en", theme = "light" } = {}) {
  return urlFor(state, { ...stage3bScreenQuery(screen, state), lang, theme });
}

const visible = (el) =>
  Boolean(
    el &&
      !el.closest("[hidden]") &&
      getComputedStyle(el).display !== "none" &&
      getComputedStyle(el).visibility !== "hidden" &&
      el.getBoundingClientRect().height > 0
  );

export async function waitForStage3bScreen(page, screen) {
  const timeout = 30000;
  if (screen.legacy) {
    await page.waitForFunction(
      () => {
        const q = (s) => document.querySelector(s);
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
        return Boolean(vis(q("#legacyTaskSection")) || vis(q("#legacyApprovalSection")) || vis(q("#taskControlCard")) || vis(q("#goalRevisionCard")));
      },
      null,
      { timeout }
    );
    await page.waitForTimeout(900);
    return;
  }
  // Stage 6A: the 11-section stack is replaced by 4 tabs; workspace readiness no
  // longer requires every section to be visible at once. Sections stay in the DOM
  // (hidden panels) and are opened per tab by gotoStage3bScreen.
  if (await isStage6a(page)) {
    await waitWorkbenchReady(page, { timeout });
    await page.waitForFunction(() => {
      const q = (s) => document.querySelector(s);
      const title = q("#consoleWorkspaceTitle");
      const activity = q("#consoleActivity");
      const context = q("#consoleContextAudit");
      const stateOk = ["ok", "empty", "error"].includes(activity?.getAttribute("data-state") || "") &&
        ["ok", "empty", "error"].includes(context?.getAttribute("data-state") || "");
      const sections = ["consoleWorkbenchOverview", "consoleApprovals", "consoleSopPanel", "consoleEvidencePanel", "consoleActivity", "consoleContextAudit", "consoleGoalRevision", "consoleControls", "consoleSteer", "consoleTakeover"].every((id) => Boolean(q("#" + id)));
      const legacyVisible = Boolean(q("#legacyTaskSection") && q("#legacyTaskSection").getClientRects().length > 0 && !q("#legacyTaskSection").closest("[hidden]"));
      return Boolean(title && (title.textContent || "").trim() && sections && stateOk && !legacyVisible);
    }, null, { timeout });
    await page.waitForTimeout(650);
    return;
  }
  await page.waitForFunction(
    () => {
      const q = (s) => document.querySelector(s);
      const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
      const title = q("#consoleWorkspaceTitle");
      const overview = q("#consoleWorkbenchOverview");
      const approvals = q("#consoleApprovals");
      const panels = q("#consoleWorkspacePanels");
      const activity = q("#consoleActivity");
      const context = q("#consoleContextAudit");
      const goal = q("#consoleGoalRevision");
      const controls = q("#consoleControls");
      const steer = q("#consoleSteer");
      const takeover = q("#consoleTakeover");
      const nativeSections = [goal, controls, steer, takeover].filter(Boolean).length;
      const stateOk = ["ok", "empty", "error"].includes(activity?.getAttribute("data-state") || "") &&
        ["ok", "empty", "error"].includes(context?.getAttribute("data-state") || "");
      return Boolean(
        title && (title.textContent || "").trim() &&
          vis(overview) && vis(approvals) && vis(panels) &&
          nativeSections >= 4 && stateOk &&
          !vis(q("#legacyTaskSection")) && !vis(q("#legacyApprovalSection")) &&
          !vis(q("#taskControlCard")) && !vis(q("#steerCard")) && !vis(q("#takeoverCard")) && !vis(q("#goalRevisionCard"))
      );
    },
    null,
    { timeout }
  );
  await page.waitForTimeout(650);
}

export async function gotoStage3bScreen(page, screen, state, { lang = "en", theme = "light" } = {}) {
  await page.goto(stage3bScreenUrl(screen, state, { lang, theme }), { waitUntil: "domcontentloaded" });
  await waitForStage3bScreen(page, screen);
  // Stage 6A: P3/P4/steer/takeover live in the Goal & Controls tab (P6 confirm
  // stays inline in 6A). Open it so the checks interact with visible controls;
  // legacy ?legacy=1 keeps its own shell.
  if (!screen.legacy && (await isStage6a(page))) {
    await openWorkbenchTab(page, screen.tab || "goal");
  }
  if (screen.scrollTo) {
    const loc = page.locator(screen.scrollTo).first();
    if (await loc.count()) {
      await loc.scrollIntoViewIfNeeded();
      await page.waitForTimeout(300);
    }
  }
}

/**
 * Prepare an interactive state for screenshots / layout (confirm dialogs,
 * draft diff + JSON drawer, simulated error retention). Uses only contract
 * selectors and never submits a write unless the screen intentionally shows a
 * simulated error (route intercepted before the request reaches the server).
 */
export async function prepareStage3bScreen(page, screen, state) {
  const prep = screen.prepare;
  if (!prep) return;
  if (prep === "goal-diff-json") {
    const inst = page.locator("#consoleGoalInstruction");
    if (await inst.count()) {
      await inst.fill("ui-stage3b draft instruction: update the workbench footer copy");
    }
    const addAllow = page.locator('#consoleGoalEditor [data-wb-action="goal-add-clause"][data-side="allow"]').first();
    if (await addAllow.count()) {
      await addAllow.click();
      await page.waitForTimeout(200);
    }
    const json = page.locator("#consoleGoalJsonDrawer summary");
    if (await json.count()) {
      await json.click();
      await page.waitForTimeout(250);
    }
    await page.waitForTimeout(250);
    return;
  }
  if (prep === "control-confirm-stop") {
    const stop = page.locator("#consoleControlStop");
    if ((await stop.count()) && (await stop.isEnabled().catch(() => false))) {
      await stop.click({ timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(350);
    }
    return;
  }
  if (prep === "takeover-confirm") {
    await page.waitForFunction(() => {
      const r = document.querySelector("#consoleTakeoverReview");
      const s = document.querySelector("#consoleTakeoverTarget");
      return Boolean(r && !r.disabled && s && s.options.length >= 1);
    }, null, { timeout: 15000 }).catch(() => {});
    const reason = page.locator("#consoleTakeoverReason");
    const review = page.locator("#consoleTakeoverReview");
    if ((await reason.count()) && (await reason.isVisible().catch(() => false)) && (await review.count()) && (await review.isEnabled().catch(() => false))) {
      await reason.fill("Stage 3B screenshot takeover reason").catch(() => {});
      await review.click({ timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(350);
    }
    return;
  }
  if (prep === "takeover-cross-confirm") {
    await page.waitForFunction(() => {
      const s = document.querySelector("#consoleTakeoverTarget");
      return Boolean(s && [...s.options].some((o) => o.value === "N11"));
    }, null, { timeout: 15000 }).catch(() => {});
    const target = page.locator("#consoleTakeoverTarget");
    const reason = page.locator("#consoleTakeoverReason");
    const review = page.locator("#consoleTakeoverReview");
    if ((await target.count()) && (await target.isEnabled().catch(() => false)) && (await reason.count()) && (await review.count()) && (await review.isEnabled().catch(() => false))) {
      await target.selectOption("N11").catch(() => {});
      await reason.fill("Stage 3B cross-node takeover screenshot").catch(() => {});
      await review.click({ timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(350);
    }
    return;
  }
  if (prep === "goal-error") {
    await page.route("**/api/v1/tasks/*/goals", async (route) => {
      if (route.request().method() === "POST") {
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({ code: "REV_CONFLICT", message: "task revision changed" }),
        });
        return;
      }
      await route.continue();
    });
    const reason = page.locator("#consoleGoalReason");
    const submit = page.locator("#consoleGoalSubmit");
    if ((await reason.count()) && (await reason.isVisible().catch(() => false)) && (await submit.count()) && (await submit.isEnabled().catch(() => false))) {
      await reason.fill("Stage 3B screenshot revision reason").catch(() => {});
      await submit.click({ timeout: 5000 }).catch(() => {});
      await page.waitForFunction(() => Boolean(document.querySelector("#consoleGoalError")), null, { timeout: 15000 }).catch(() => {});
      await page.waitForTimeout(600);
    }
    return;
  }
  if (prep === "control-error") {
    await page.route("**/api/v1/tasks/*/commands", async (route) => {
      if (route.request().method() === "POST") {
        await route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({ code: "INVALID_TASK_STATE", message: "task phase does not allow this control" }),
        });
        return;
      }
      await route.continue();
    });
    const replan = page.locator("#consoleControlReplan");
    if ((await replan.count()) && (await replan.isEnabled().catch(() => false))) {
      await replan.click({ timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(300);
      const submit = page.locator("#consoleControlConfirmSubmit");
      if ((await submit.count()) && (await submit.isEnabled().catch(() => false))) {
        await submit.click({ timeout: 5000 }).catch(() => {});
        await page.waitForFunction(() => Boolean(document.querySelector("#consoleControlError")), null, { timeout: 15000 }).catch(() => {});
        await page.waitForTimeout(600);
      }
    }
    return;
  }
}
