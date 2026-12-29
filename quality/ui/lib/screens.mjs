/*
 * Stage 1A screenshot/check screen matrix and selector contract.
 *
 * Keep this file in sync with clients/web/console (task-119/121). Query
 * parameters used here are pinned by console/main.js:
 *   ?lang=zh|en  ?theme=light|dark  ?view=needs|progress|done|overview|nodes|settings|advanced|create
 *   ?project=P9|P10  ?task=<id>&approval=<id>  ?legacy=1
 */

export const NAV_VIEWS = Object.freeze([
  "needs",
  "progress",
  "done",
  "overview",
  "nodes",
  "settings",
  "advanced",
]);

// Console nav buttons use attribute values "needs-you"/"in-progress" while
// view aliases ("needs"/"progress") are accepted by ?view= and state.view.
export const NAV_DATA = Object.freeze({
  needs: "needs-you",
  progress: "in-progress",
});

export function navDataValue(view) {
  return NAV_DATA[view] || view;
}

export const SELECTORS = Object.freeze({
  root: "#consoleRoot",
  shell: "#consoleShell",
  sidebar: "#consoleSidebar",
  main: "#consoleMain",
  view: "#consoleView",
  viewTitle: "#consoleViewTitle",
  viewSubtitle: "#consoleViewSubtitle",
  legacyShell: "#legacyShell",
  legacyBanner: "#consoleLegacyBanner",
  nav: (view) => `.ac-nav-item[data-nav="${navDataValue(view)}"]:not([data-mobile-nav])`,
  mobileNav: (view) => `#consoleMobileNav .ac-nav-item[data-nav="${navDataValue(view)}"]`,
  needsRows: "[data-needs-row]",
  needsList: "#consoleNeedsList",
  taskRows: "[data-task-row]",
  taskRow: (taskId) => `[data-task-row][data-task-id="${taskId}"]`,
  reviewNeeds: (approvalId) => `[data-needs-row] [data-action="review"][data-approval-id="${approvalId}"]`,
  reviewTask: (taskId) => `[data-task-row][data-task-id="${taskId}"] [data-action="review"]`,
  workspace: "#consoleWorkspace",
  workspaceDetails: "#consoleWorkspaceDetails",
  workspaceTitle: "#consoleWorkspaceTitle",
  backButton: "#consoleBackButton",
  legacyTask: "#legacyTaskSection",
  legacyApproval: "#legacyApprovalSection",
  overview: "#consoleOverview",
  overviewMetrics: "#consoleOverviewMetrics",
  overviewGeneratedAt: "#consoleOverviewGeneratedAt",
  nodes: "#consoleNodes",
  nodeList: "[data-node-list]",
  nodeRow: (nodeId) => `.ac-node-row[data-node-id="${nodeId}"]`,
  settings: "#consoleSettings",
  projectInput: "#consoleProject",
  projectSetting: "#consoleSettingsProject",
  langToggle: "#consoleLangToggle",
  themeToggle: "#consoleThemeToggle",
  langChoice: (lang) => `[data-lang-choice="${lang}"]`,
  themeChoice: (theme) => `[data-theme-choice="${theme}"]`,
  pendingIndicator: "#consolePendingIndicator",
  newTask: "#consoleNewTask",
  refresh: "#consoleRefresh",
  identity: "#consoleIdentity",
  advanced: "#consoleAdvanced",
  legacyCreate: "#legacyCreateSection",
});

export const STAGE_1A_SCREENS = Object.freeze([
  {
    name: "empty",
    state: "empty-project",
    actor: "operator",
    view: "needs",
    project: "P10",
    wait: "empty",
    description: "Empty project P10 (Needs you + task groups empty states).",
  },
  {
    name: "needs",
    state: "needs-pending-approvals",
    actor: "carol",
    view: "needs",
    project: "P9",
    wait: "needs",
    description: "Populated Needs you: 3 server-actionable pending approvals (single N=1, quorum 0/2, quorum 1/2 partial).",
  },
  {
    name: "in-progress",
    state: "in-progress-tasks",
    actor: "carol",
    view: "progress",
    project: "P9",
    wait: "progress",
    description: "In-progress list: RUNNING and QUEUED tasks.",
  },
  {
    name: "done",
    state: "done-tasks",
    actor: "carol",
    view: "done",
    project: "P9",
    wait: "done",
    description: "Done list: controlled-fix DONE task and GitHub issue-origin dual-approval DONE task.",
  },
  {
    name: "workspace",
    state: "workspace-pending-quorum-partial",
    actor: "carol",
    taskKey: "pendingQuorumPartial",
    approvalKey: "pendingQuorumPartial",
    project: "P9",
    wait: "workspace",
    description: "Task workspace opened from a pending quorum approval deep link (PENDING 1/2): Stage 3A native workbench default (overview/approvals/activity/context/handoff + SOP/evidence panels); migrated legacy read cards hidden, legacy control cards in labeled area; `?legacy=1` full fallback; no auto-decision.",
  },
  {
    name: "overview",
    state: "overview",
    actor: "carol",
    view: "overview",
    project: "P9",
    wait: "overview",
    description: "Read-only project overview (tasks, approvals, queue, nodes, evidence metrics).",
  },
  {
    name: "nodes",
    state: "nodes",
    actor: "carol",
    view: "nodes",
    project: "P9",
    wait: "nodes",
    description: "Read-only nodes: N10 online, N3 offline.",
  },
  {
    name: "settings",
    state: "settings",
    actor: "carol",
    view: "settings",
    project: "P9",
    wait: "settings",
    description: "Settings: identity, project, language, theme, auto-refresh/approver-queue, clear prefs.",
  },
  {
    name: "error-invalid-deep-link",
    state: "invalid-task-deep-link-error",
    actor: "carol",
    project: "P9",
    query: { task: "../bad id" },
    wait: "workspace-error",
    description: "Console error for a malformed ?task= deep link (unsafe id rejected before any API load; actionable error + Back; no fake workspace, no auto-decision, no writes).",
  },
  {
    name: "error-offline",
    state: "offline-stale-banner",
    actor: "carol",
    view: "needs",
    project: "P9",
    wait: "offline-banner",
    prepare: "offline-refresh",
    expectedHttpStatuses: [503],
    expectedConsoleErrorPattern: "Failed to load resource: the server responded with a status of 503",
    description: "Offline/stale-data state: refresh fails (simulated 503s), warning banner explains stale data, last-loaded Needs rows remain visible; expected simulated errors are whitelisted in manifest.",
  },
]);

// Stage 1B natural-language create wizard (task-121). Query hooks:
// ?view=create[&scenario=<pack>][&step=1..4]; scenario prefill applies only
// when no draft exists (fresh browser context per capture).
export const STAGE_1B_SCREENS = Object.freeze([
  {
    name: "create-step1",
    state: "create-step1-requirement-compiled",
    actor: "carol",
    view: "create",
    project: "P9",
    wait: "wizard-step1",
    prepare: "fill-requirement",
    description: "Wizard step 1: natural-language requirement (localized), character counter, examples/pack templates, auto-compile status (no Goal JSON required).",
  },
  {
    name: "create-step2-clauses",
    state: "create-step2-clauses-preflight",
    actor: "carol",
    view: "create",
    project: "P9",
    wait: "wizard-step2",
    prepare: "custom-to-step2",
    description: "Wizard step 2 (custom requirement): allow/deny/requirement/acceptance clause groups, questions, deterministic preflight.",
  },
  {
    name: "create-step2-questions",
    state: "create-step2-unresolved-question",
    actor: "carol",
    view: "create",
    project: "P9",
    wait: "wizard-step2",
    prepare: "custom-question-to-step2",
    scrollTo: "#wizardQuestions",
    description: "Wizard step 2: unresolved question card (conflicting query writeback) with edit-requirement action and non-blocking preflight warnings.",
  },
  {
    name: "create-step2-pack",
    state: "create-step2-dual-approval-pack",
    actor: "carol",
    view: "create",
    scenario: "dual-approval",
    step: 2,
    wait: "wizard-step2",
    description: "Wizard step 2 with the dual-approval scenario pack prefilled (pack policy stays authoritative; read-only quorum policy).",
  },
  {
    name: "create-step3-node-policy",
    state: "create-step3-node-policy",
    actor: "carol",
    view: "create",
    scenario: "dual-approval",
    step: 3,
    wait: "wizard-step3",
    prepare: "select-node",
    description: "Wizard step 3: node cards (N10 online/selected, N3 offline), read-only dual-approval policy (maker-checker, required 2), advanced execution fields.",
  },
  {
    name: "create-step4-summary",
    state: "create-step4-summary-confirmed",
    actor: "carol",
    view: "create",
    scenario: "dual-approval",
    step: 4,
    wait: "wizard-step4",
    prepare: "confirm-create",
    description: "Wizard step 4: human-language summary, idempotency key/clientTaskId, explicit confirmation checked, single Create task action (not auto-submitted).",
  },
  {
    name: "create-advanced-json",
    state: "create-step4-advanced-json",
    actor: "carol",
    view: "create",
    scenario: "dual-approval",
    step: 4,
    wait: "wizard-advanced",
    prepare: "open-advanced",
    scrollTo: "#wizardAdvancedJson",
    description: "Wizard step 4 advanced/developer JSON drawer (collapsed by default; optional import/export/view only).",
  },
]);

export function screenQuery(screen, state) {
  const query = {};
  if (screen.query) Object.assign(query, screen.query);
  if (screen.lang) query.lang = screen.lang;
  if (screen.theme) query.theme = screen.theme;
  if (screen.view) query.view = screen.view;
  if (screen.project) query.project = screen.project;
  if (screen.scenario) query.scenario = screen.scenario;
  if (screen.step) query.step = screen.step;
  if (screen.legacy) query.legacy = true;
  if (screen.taskKey) {
    const task = state.tasks[screen.taskKey];
    if (!task) throw new Error(`fixture task missing for screen ${screen.name}: ${screen.taskKey}`);
    query.task = task.taskId;
  }
  if (screen.approvalKey) {
    const task = state.tasks[screen.approvalKey];
    if (!task || !task.approvalId) {
      throw new Error(`fixture approval missing for screen ${screen.name}: ${screen.approvalKey}`);
    }
    query.approval = task.approvalId;
  }
  return query;
}

export function matrixViewports() {
  return [
    { name: "1440x900", width: 1440, height: 900, kind: "full" },
    { name: "390x844", width: 390, height: 844, kind: "full" },
  ];
}

export function spotViewport() {
  return { name: "1024x768", width: 1024, height: 768, kind: "spot" };
}

export const EXPECTED_TITLES = Object.freeze({
  needs: ["Correct timeline query boundary", "Harden the login page", "Enforce session timeout"],
  progress: ["Refine timeline filters", "Add empty-state illustration"],
  done: ["Update footer copy", "Fix the login page"],
});

async function waitUntil(page, fn, arg, { timeout = 20000, label = "condition" } = {}) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate(fn, arg);
      if (last === true) return;
    } catch (error) {
      last = { error: String(error) };
    }
    await new Promise((resolve) => setTimeout(resolve, 120));
  }
  throw new Error(`screen wait failed (${label}): ${JSON.stringify(last)}`);
}

async function waitTitlesWithRetry(page, fn, arg, label) {
  try {
    await waitUntil(page, fn, arg, { label, timeout: 12000 });
  } catch (firstError) {
    // Detail-title enrichment is asynchronous (bounded cache, concurrency 4).
    // Failures are cached per taskId+rev by the console (so a transient detail
    // fetch error would otherwise keep the clientTaskId fallback for that rev).
    // First try a manual refresh; if the failed entry is cached, reload the page
    // to start from a fresh detail cache. Both retries still fail on real API
    // or title bugs, so this does not mask a product failure.
    try {
      const refresh = page.locator("#consoleRefresh");
      if (await refresh.isVisible({ timeout: 1000 })) {
        await refresh.click({ timeout: 2000 });
        await page.waitForTimeout(600);
      }
    } catch {
      // best-effort retry trigger
    }
    try {
      await waitUntil(page, fn, arg, { label: `${label} (after refresh)`, timeout: 6000 });
    } catch {
      await page.reload({ waitUntil: "domcontentloaded" });
      await page.waitForTimeout(700);
      await waitUntil(page, fn, arg, { label: `${label} (after reload)`, timeout: 20000 });
    }
  }
}

export async function waitForScreen(page, screen, state) {
  const wait = screen.wait;
  if (wait === "console-error") {
    await waitUntil(
      page,
      () => {
        const box = document.querySelector("#consoleError");
        const retry = document.querySelector("#consoleRetry");
        const loading = Array.from(document.querySelectorAll("#consoleView [data-state=loading]")).filter(
          (node) => !node.closest("[hidden]") && node.getBoundingClientRect().height > 0
        ).length;
        const visible = (el) =>
          Boolean(el && !el.hidden && el.getBoundingClientRect().height > 0 && getComputedStyle(el).display !== "none");
        return Boolean(visible(box) && retry && visible(retry) && (box.innerText || "").trim().length > 20 && loading === 0);
      },
      null,
      { label: "console error + retry", timeout: 20000 }
    );
    return;
  }
  if (wait === "workspace-error") {
    await waitUntil(
      page,
      () => {
        const box = document.querySelector("#consoleWorkspaceError");
        const visible = (el) =>
          Boolean(el && !el.hidden && el.getBoundingClientRect().height > 0 && getComputedStyle(el).display !== "none");
        const loading = Array.from(document.querySelectorAll("#consoleView [data-state=loading]")).filter(
          (node) => !node.closest("[hidden]") && node.getBoundingClientRect().height > 0
        ).length;
        return Boolean(
          visible(box) &&
            (box.getAttribute("role") || "") === "alert" &&
            (box.getAttribute("data-workspace-error") || "").length > 0 &&
            (box.innerText || "").trim().length > 20 &&
            loading === 0 &&
            document.querySelectorAll("#consoleWorkspaceError button, #consoleWorkspaceError a").length >= 1
        );
      },
      null,
      { label: "workspace error + actionable control", timeout: 20000 }
    );
    return;
  }
  if (wait === "offline-banner") {
    await waitUntil(
      page,
      () => {
        const notice = document.querySelector("#consoleNotice");
        const visible = (el) =>
          Boolean(el && !el.hidden && el.getBoundingClientRect().height > 0 && getComputedStyle(el).display !== "none");
        const rows = document.querySelectorAll("[data-needs-row]").length;
        const loading = Array.from(document.querySelectorAll("#consoleView [data-state=loading]")).filter(
          (node) => !node.closest("[hidden]") && node.getBoundingClientRect().height > 0
        ).length;
        return Boolean(
          visible(notice) &&
            (notice.getAttribute("data-tone") || "") === "warning" &&
            /Connection issue|连接异常/.test(notice.innerText || "") &&
            rows === 3 &&
            loading === 0
        );
      },
      null,
      { label: "offline stale-data banner", timeout: 20000 }
    );
    return;
  }
  if (wait === "workspace-task") {
    await waitUntil(
      page,
      () => {
        const title = document.querySelector("#consoleWorkspaceTitle");
        const details = document.querySelector("#consoleWorkspaceDetails");
        const legacyTask = document.querySelector("#legacyTaskSection");
        const native = document.querySelector("#consoleWorkbenchOverview, #consoleApprovals");
        const visible = (el) =>
          Boolean(el && el.getBoundingClientRect().height > 0 && getComputedStyle(el).display !== "none");
        return Boolean(
          title &&
            (title.textContent || "").trim().length > 0 &&
            details &&
            details.children.length > 0 &&
            (visible(native) || visible(legacyTask)) &&
            document.body.classList.contains("console-workspace")
        );
      },
      null,
      { label: "workspace header (task, approval optional)" }
    );
    return;
  }
  if (wait === "empty") {
    await waitUntil(
      page,
      () => {
        const empties = document.querySelectorAll("#consoleView [data-empty]");
        const taskRows = document.querySelectorAll("[data-task-row]").length;
        const needsRows = document.querySelectorAll("[data-needs-row]").length;
        const loading = document.querySelectorAll("#consoleView [data-state=loading]").length;
        return empties.length > 0 && taskRows === 0 && needsRows === 0 && loading === 0;
      },
      null,
      { label: "empty project" }
    );
    return;
  }
  if (wait === "needs") {
    await waitTitlesWithRetry(
      page,
      (titles) => {
        const rows = Array.from(document.querySelectorAll("[data-needs-row]"));
        if (rows.length !== 3) return { rows: rows.length };
        const rendered = rows.map((row) => (row.querySelector("[data-task-title]") || {}).textContent || "");
        const missing = titles.filter((title) => !rendered.includes(title));
        return missing.length === 0 ? true : { missing, rendered };
      },
      EXPECTED_TITLES.needs,
      "needs rows + enriched titles"
    );
    return;
  }
  if (wait === "progress" || wait === "done") {
    await waitTitlesWithRetry(
      page,
      ({ titles, expected }) => {
        const rows = Array.from(document.querySelectorAll("[data-task-row]"));
        const visible = rows.filter((row) => !row.closest("[hidden]"));
        if (visible.length !== expected) return { rows: visible.length };
        const rendered = visible.map((row) => (row.querySelector("[data-task-title]") || {}).textContent || "");
        const missing = titles.filter((title) => !rendered.includes(title));
        return missing.length === 0 ? true : { missing, rendered };
      },
      { titles: EXPECTED_TITLES[wait], expected: EXPECTED_TITLES[wait].length },
      `${wait} rows + enriched titles`
    );
    return;
  }
  if (wait === "overview") {
    await waitUntil(
      page,
      () => {
        const overview = document.querySelector("#consoleOverview[data-overview]");
        const tasks = document.querySelector('[data-metric="tasks"] .ac-metric-value');
        const loading = document.querySelectorAll("#consoleView [data-state=loading]").length;
        return Boolean(overview && tasks && tasks.textContent.trim() === "7" && loading === 0);
      },
      null,
      { label: "overview metrics" }
    );
    return;
  }
  if (wait === "nodes") {
    await waitUntil(
      page,
      () => {
        const rows = document.querySelectorAll("#consoleNodes .ac-node-row[data-node-id]");
        return rows.length === 2;
      },
      null,
      { label: "node rows" }
    );
    return;
  }
  if (wait === "settings") {
    await waitUntil(
      page,
      () =>
        Boolean(
          document.querySelector("#consoleSettings") &&
            document.querySelector('[data-settings-panel="identity"]')
        ),
      null,
      { label: "settings panels" }
    );
    return;
  }
  if (wait === "workspace") {
    await waitUntil(
      page,
      () => {
        const title = document.querySelector("#consoleWorkspaceTitle");
        const details = document.querySelector("#consoleWorkspaceDetails");
        const legacyTask = document.querySelector("#legacyTaskSection");
        const legacyApproval = document.querySelector("#legacyApprovalSection");
        const approvalWrap = document.querySelector("#consoleWorkspaceApproval");
        const native = document.querySelector("#consoleWorkbenchOverview, #consoleApprovals");
        const visible = (el) =>
          Boolean(el && el.getBoundingClientRect().height > 0 && getComputedStyle(el).display !== "none");
        const loading = Array.from(
          document.querySelectorAll("#consoleView [data-state=loading], #consoleWorkspace [aria-busy='true']")
        ).filter((node) => !node.closest("[hidden]") && node.getBoundingClientRect().height > 0).length;
        const legacyReady = Boolean(
          approvalWrap &&
            (approvalWrap.textContent || "").trim().length > 0 &&
            visible(legacyTask) &&
            visible(legacyApproval)
        );
        // Stage 6A: 4-tab workspace — the active tabpanel is enough (sections in
        // other tabs stay in the DOM hidden); legacy single-stack predicate kept
        // as fallback for pre-6A trees.
        const tabs = document.querySelector("#consoleWorkspaceTabs");
        const activePanel = document.querySelector('[role="tabpanel"][data-tab-panel]:not([hidden])');
        const nativeReady = tabs ? Boolean(visible(tabs) && activePanel) : Boolean(visible(native) && visible(document.querySelector("#consoleWorkspacePanels")));
        return Boolean(
          title &&
            (title.textContent || "").trim().length > 0 &&
            details &&
            details.children.length > 0 &&
            (nativeReady || legacyReady) &&
            loading === 0 &&
            document.body.classList.contains("console-workspace")
        );
      },
      null,
      { label: "workspace header + legacy cards" }
    );
    return;
  }
  if (wait === "wizard-step1") {
    await waitUntil(
      page,
      () => {
        const root = document.querySelector("#consoleWizard");
        const panel = document.querySelector('[data-wizard-panel="1"]');
        const req = document.querySelector("#wizardRequirement");
        const current = document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]');
        const status = document.querySelector("#wizardCompileStatus");
        const next = document.querySelector("#wizardNext1");
        const text = status ? status.innerText || "" : "";
        return Boolean(
          root &&
            panel &&
            !panel.hidden &&
            getComputedStyle(panel).display !== "none" &&
            req &&
            req.value.trim().length > 0 &&
            current &&
            current.getAttribute("data-wizard-step") === "1" &&
            /Compiled:|已编译：/.test(text) &&
            next &&
            !next.disabled
        );
      },
      null,
      { label: "wizard step 1 compiled", timeout: 25000 }
    );
    return;
  }
  if (wait === "wizard-step2") {
    await waitUntil(
      page,
      () => {
        const panel = document.querySelector('[data-wizard-panel="2"]');
        const current = document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]');
        const cards = panel ? panel.querySelectorAll("[data-clause-card]").length : 0;
        const preflight = document.querySelector("#wizardPreflight");
        return Boolean(
          panel &&
            !panel.hidden &&
            getComputedStyle(panel).display !== "none" &&
            current &&
            current.getAttribute("data-wizard-step") === "2" &&
            cards >= 2 &&
            preflight &&
            (preflight.innerText || "").trim().length > 0
        );
      },
      null,
      { label: "wizard step 2 clauses/preflight", timeout: 25000 }
    );
    return;
  }
  if (wait === "wizard-step3") {
    await waitUntil(
      page,
      () => {
        const panel = document.querySelector('[data-wizard-panel="3"]');
        const current = document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]');
        const nodes = panel ? panel.querySelectorAll("#wizardNodes [data-node-id]").length : 0;
        const selected = panel ? panel.querySelector('#wizardNodes [data-node-selected="true"]') : null;
        const policy = document.querySelector("#wizardPolicyBox");
        const next = document.querySelector("#wizardNext3");
        return Boolean(
          panel &&
            !panel.hidden &&
            getComputedStyle(panel).display !== "none" &&
            current &&
            current.getAttribute("data-wizard-step") === "3" &&
            nodes >= 2 &&
            selected &&
            policy &&
            (policy.innerText || "").trim().length > 0 &&
            next &&
            !next.disabled
        );
      },
      null,
      { label: "wizard step 3 nodes/policy", timeout: 25000 }
    );
    return;
  }
  if (wait === "wizard-step4" || wait === "wizard-advanced") {
    await waitUntil(
      page,
      () => {
        const panel = document.querySelector('[data-wizard-panel="4"]');
        const current = document.querySelector('#consoleWizard [data-wizard-step][aria-current="step"]');
        const summary = document.querySelector("#wizardSummary");
        const create = document.querySelector("#wizardCreateButton");
        const confirm = document.querySelector("#wizardConfirmCreate");
        return Boolean(
          panel &&
            !panel.hidden &&
            getComputedStyle(panel).display !== "none" &&
          current &&
          current.getAttribute("data-wizard-step") === "4" &&
          summary &&
          /N10/.test(summary.innerText || "") &&
          create &&
            confirm &&
            confirm.checked &&
            !create.disabled
        );
      },
      null,
      { label: "wizard step 4 summary + confirm", timeout: 25000 }
    );
    if (wait === "wizard-advanced") {
      await waitUntil(
        page,
        () => {
          const details = document.querySelector("#wizardAdvancedJson");
          const json = document.querySelector("#wizardGoalJson");
          return Boolean(
            details &&
              details.open &&
              json &&
              json.getBoundingClientRect().height > 0 &&
              (json.value || "").includes('"allow"')
          );
        },
        null,
        { label: "wizard advanced JSON open", timeout: 12000 }
      );
    }
    return;
  }
  throw new Error(`unknown screen wait type: ${wait}`);
}
