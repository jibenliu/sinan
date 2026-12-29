/*
 * Final rename-round (Sinan) screenshot / audit screen matrix + helpers.
 * Covers: unauthenticated login landing, Needs (rows / error), task list,
 * workbench, approval review note (new A3-reason copy), palette, dock, help,
 * legacy fallback, offline banner, mobile topbar, Needs 503 error state.
 *
 * Brand contract (web task-152): title "Sinan — Minimal Client"; consoleTitle
 * "Sinan Console"/"Sinan 控制台"; brand mark "SN"; manifest/icons Sinan;
 * technical ids unchanged (X-AgentConsistency-*, ac-web-shell-v3, ac.ui.v1.*).
 */
import { urlFor } from "./harness.mjs";
import { isStage6a, openWorkbenchTab, openDisclosure, openProfileMenu } from "./stage6a_nav.mjs";
import { STAGE5_CAPTURE_CONFIGS } from "./stage5_screens.mjs";

export const RENAME_CAPTURE_CONFIGS = STAGE5_CAPTURE_CONFIGS;

const NEW_A3_EN =
  "Review notes are not stored on the server and are not attached to approval decisions; this console submits decisions without a reason. A3 reason visibility/delivery is not enabled here.";

export const RENAME_SCREENS = [
  {
    name: "login",
    actor: null,
    view: null,
    unauthenticated: true,
    capture: "full",
    wait: "login",
    description:
      "Unauthenticated login/redirect landing (web root with no trusted identity headers; an auth proxy would intercept /identity): Sinan brand/title, no fake approvals, topbar/Needs show Queue unavailable + Retry (HTTP 401), no stale data.",
  },
  {
    name: "needs",
    actor: "carol",
    view: "needs",
    capture: "full",
    wait: "needs",
    description:
      "Needs-you main view (renamed Sinan console): sidebar brand SN/Sinan, title 'Sinan Console', server queue rows (16 for carol), count, Review-only actions; no AgentConsistency in user-facing text.",
  },
  {
    name: "list",
    actor: "carol",
    view: "tasks",
    capture: "full",
    wait: "tasks",
    description:
      "Task list view (renamed Sinan console): loaded groups/rows, topbar brand and indicators; technical data/API identifiers unchanged.",
  },
  {
    name: "workbench",
    actor: "carol",
    taskKey: "s4Run01",
    view: "workbench",
    capture: "full",
    wait: "workspace",
    description:
      "Native workbench (renamed Sinan console): brand SN/Sinan in sidebar/topbar, workbench nav, controls/steer, no AgentConsistency in rendered copy.",
  },
  {
    name: "approval-review-note",
    actor: "carol",
    taskKey: "reviewA1",
    approvalKey: "reviewA1",
    capture: "full",
    wait: "approval",
    prepare: "review-note",
    description:
      "Pending A1 CORRECTION approval detail (Stage 8 default IA: decision card/actions, optional review note, on-demand Review changes/preview) with review note + refs: current accurate A3-reason copy (session-only notes; batch sent as decision reason is stored in approval history/audit export and delivered as untrusted guidance; Stage 5B deferred), file/line refs, preview diff; Sinan brand.",
  },
  {
    name: "palette",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "palette",
    description: "Command palette overlay on the renamed Sinan console: actions/nav/tasks/needs; brand-free overlay copy; no AgentConsistency.",
  },
  {
    name: "dock",
    actor: "carol",
    view: "needs",
    capture: "viewport",
    wait: "needs",
    prepare: "dock",
    description: "Needs-you dock overlay on the renamed Sinan console: rows/Review-only/View all; no brand leakage.",
  },
  {
    name: "help",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "help",
    description: "Shortcuts/help dialog on the renamed Sinan console: shortcut rows + timeout note; no AgentConsistency.",
  },
  {
    name: "legacy",
    actor: "carol",
    taskKey: "p4Running",
    legacy: true,
    capture: "full",
    wait: "legacy",
    description:
      "Legacy fallback (?legacy=1): legacy topbar h1 'Sinan' + subtitle; legacy task/control cards; no native overlays; technical ids unchanged.",
  },
  {
    name: "offline",
    actor: "carol",
    view: "tasks",
    capture: "full",
    wait: "tasks",
    prepare: "offline",
    description: "Offline banner on the renamed Sinan console: in-flow pointer-events:none cached-shell bar (en/zh), topbar/palette/nav remain reachable; no fake data.",
  },
  {
    name: "topbar-mobile",
    actor: "carol",
    view: "needs",
    capture: "viewport",
    wait: "needs",
    configs: ["390x844-light-en", "390x844-dark-zh", "320x700-light-en"],
    description: "Renamed mobile topbar (390/320, light/dark, en/zh): Sinan brand mark/name, topbar Needs entry, no overflow, 44px targets.",
  },
  {
    name: "needs-error",
    actor: "carol",
    view: "needs",
    capture: "full",
    wait: "needs-error",
    prepare: "needs-error",
    description:
      "Stage 5A P2-2 fix on overview 503 (Stage 8 IA): Needs-you main section shows #consoleNeedsSectionError ('Queue unavailable'/'队列不可用' + Retry, count '—', no stale rows, data-needs-state='unavailable'); topbar Needs entry remains visible with count 0 (legacy indicator hidden); dock still error+Retry; normal empty state only after a successful overview load.",
  },
];

export function renameScreenUrl(screen, state, { lang = "en", theme = "light" } = {}) {
  if (screen.unauthenticated) return `${state.webUrl}/?lang=${encodeURIComponent(lang)}&theme=${encodeURIComponent(theme)}`;
  const options = { project: "P9", lang, theme };
  if (screen.legacy) options.legacy = "1";
  if (screen.view) options.view = screen.view;
  if (screen.taskKey) options.task = state.tasks[screen.taskKey].taskId;
  if (screen.approvalKey) options.approval = state.tasks[screen.approvalKey].approvalId;
  return urlFor(state, options);
}

export function renameScreenConfigs(screen) {
  if (screen.configs) return RENAME_CAPTURE_CONFIGS.filter((c) => screen.configs.includes(c.name));
  return RENAME_CAPTURE_CONFIGS;
}

export async function installRenameRoutes(page, screen) {
  if (screen.prepare === "needs-error") {
    await page.route("**/api/v1/projects/P9/overview", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }) });
    });
  }
}

async function waitBase(page, screen, timeout = 30000) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate((wait) => {
        const q = (s) => document.querySelector(s);
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
        if (wait === "legacy") {
          // Legacy shell (?legacy=1) never shows #consoleRoot/#consoleTopbar; its .topbar h1 is Sinan.
          return { ready: Boolean(document.body.classList.contains("legacy-mode") && vis(q("#legacyTaskSection")) && q(".topbar h1")), legacy: true };
        }
        if (!vis(q("#consoleRoot")) && !q("#consoleTopbar")) return { ready: false, step: "root" };
        if (wait === "login") return { ready: Boolean(q("#consoleTopbar") && (q("#consoleNeedsSectionError") || q("#consolePendingIndicator"))), err: Boolean(q("#consoleNeedsSectionError")) };
        if (wait === "tasks") return { ready: document.querySelectorAll("[data-task-row]").length > 0 && Boolean(q("#consolePendingIndicator")), rows: document.querySelectorAll("[data-task-row]").length };
        if (wait === "needs") return { ready: Boolean(q("#consoleNeedsList") && document.querySelectorAll("[data-needs-row]").length > 0), rows: document.querySelectorAll("[data-needs-row]").length };
        if (wait === "needs-error") return { ready: Boolean(q("#consoleNeedsSectionError") && q("#consolePendingIndicator") && q("#consolePendingIndicator").getAttribute("data-unavailable") === "true"), err: Boolean(q("#consoleNeedsSectionError")) };
        if (wait === "workspace") {
          const tabs = q("#consoleWorkspaceTabs");
          if (tabs) return { ready: Boolean(vis(tabs) && q('[role="tabpanel"][data-tab-panel]:not([hidden])') && vis(q("#consoleWorkbenchOverview"))), navKind: "tabs" };
          return { ready: Boolean(vis(q("#consoleWorkbenchOverview")) && vis(q("#consoleWorkbenchNav"))) };
        }
        if (wait === "approval") return { ready: Boolean(vis(q("#consoleApprovalDetail")) && q("#consoleApprovalPreflight") && q("#consoleReviewNote")) };
        if (wait === "legacy") return { ready: Boolean(document.body.classList.contains("legacy-mode") && vis(q("#legacyTaskSection"))) };
        return { ready: false };
      }, screen.wait || "tasks");
      if (last && last.ready) return last;
    } catch (error) {
      last = { error: String(error) };
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  throw new Error(`rename screen wait failed (${screen.name}/${screen.wait}): ${JSON.stringify(last)}`);
}

export async function gotoRenameScreen(page, screen, state, { lang = "en", theme = "light" } = {}) {
  await installRenameRoutes(page, screen);
  await page.goto(renameScreenUrl(screen, state, { lang, theme }), { waitUntil: "domcontentloaded" });
  await waitBase(page, screen);
  if (await isStage6a(page)) {
    if (screen.wait === "approval") await openWorkbenchTab(page, "approvals");
    if (screen.wait === "workspace") await openWorkbenchTab(page, "overview");
  }
  await page.waitForTimeout(350);
}

export async function prepareRenameScreen(page, screen, state, { context = null, lang = "en", theme = "light" } = {}) {
  const prep = screen.prepare;
  if (!prep) return;
  if (prep === "review-note") {
    // Stage 6A: Approvals tab + collapsed preview/review-note disclosures.
    if (await isStage6a(page)) {
      await openWorkbenchTab(page, "approvals");
      await openDisclosure(page, "preview").catch(() => {});
      await openDisclosure(page, "review-note");
    }
    await page.locator("#consoleReviewNoteInput").waitFor({ state: "visible", timeout: 15000 });
    await page.locator("#consoleReviewNoteInput").fill("Review: verify footer copy and spacing before accepting.");
    await page.locator('#consoleReviewNoteFiles button[data-review-file][data-path="web/index.html"]').first().click();
    await page.locator("#consoleReviewNoteFileSelect").selectOption("web/styles.css");
    await page.locator("#consoleReviewNoteLine").fill("41");
    await page.locator("#consoleReviewNoteAddRef").click();
    await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length === 2, null, { timeout: 8000 });
    await page.waitForTimeout(300);
    return;
  }
  if (prep === "palette") {
    // Stage 8: command palette entry lives in the profile menu; the legacy
    // #consoleCommandButton is present but hidden until the menu is opened.
    await openProfileMenu(page);
    await page.locator("#consoleCommandButton").click();
    await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden), null, { timeout: 10000 });
    await page.waitForTimeout(400);
    return;
  }
  if (prep === "dock") {
    // Stage 8: open the dock from the Needs view ("Open queue"); the legacy
    // #consolePendingIndicator is a hidden compatibility node.
    await page.locator("#consoleOpenNeedsDock").click();
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleNeedsDock") && !document.querySelector("#consoleNeedsDock").hidden && document.querySelector("#consoleNeedsDockList")), null, { timeout: 12000 });
    await page.waitForTimeout(400);
    return;
  }
  if (prep === "help") {
    // Stage 8: shortcut help lives in the profile menu.
    await openProfileMenu(page);
    await page.locator("#consoleHelpButton").click();
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleShortcutsDialog") && !document.querySelector("#consoleShortcutsDialog").hidden && document.querySelector("[data-shortcut-row]")), null, { timeout: 10000 });
    await page.waitForTimeout(400);
    return;
  }
  if (prep === "offline") {
    await context.setOffline(true);
    await page.waitForFunction(() => {
      const b = document.querySelector("#consoleOfflineBanner");
      return Boolean(b && !b.hidden && b.getBoundingClientRect().height > 0);
    }, null, { timeout: 12000 });
    await page.waitForTimeout(450);
    return;
  }
  if (prep === "needs-error") return;
  throw new Error(`unknown rename prepare: ${prep}`);
}

export { NEW_A3_EN };
