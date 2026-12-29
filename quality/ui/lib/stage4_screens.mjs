/*
 * Stage 4 screenshot / audit screen matrix + navigation helpers.
 * Contract pinned with web-dev (task-145): command palette (#consolePalette),
 * Needs-you dock (#consoleNeedsDock), workbench nav (#consoleWorkbenchNav),
 * shortcuts help (#consoleShortcutsDialog), approval preflight
 * (#consoleApprovalPreflight), offline banner (#consoleOfflineBanner).
 */
import { urlFor } from "./harness.mjs";
import { isStage6a, openProfileMenu, openWorkbenchTab } from "./stage6a_nav.mjs";

export const STAGE4_CAPTURE_CONFIGS = [
  { name: "1440x900-light-en", viewport: { width: 1440, height: 900 }, theme: "light", lang: "en" },
  { name: "1440x900-dark-en", viewport: { width: 1440, height: 900 }, theme: "dark", lang: "en" },
  { name: "1440x900-light-zh", viewport: { width: 1440, height: 900 }, theme: "light", lang: "zh" },
  { name: "1024x768-light-en", viewport: { width: 1024, height: 768 }, theme: "light", lang: "en" },
  { name: "390x844-light-en", viewport: { width: 390, height: 844 }, theme: "light", lang: "en" },
  { name: "390x844-dark-zh", viewport: { width: 390, height: 844 }, theme: "dark", lang: "zh" },
  { name: "320x700-light-en", viewport: { width: 320, height: 700 }, theme: "light", lang: "en" },
  { name: "720x450-light-en-zoom200", viewport: { width: 720, height: 450 }, theme: "light", lang: "en", zoom: "200% of 1440" },
  { name: "640x450-dark-zh-zoom200", viewport: { width: 640, height: 450 }, theme: "dark", lang: "zh", zoom: "200% of 1280" },
];

export const STAGE4_SCREENS = [
  {
    name: "palette-actions",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "palette",
    description:
      "Command palette opened from tasks view with empty query: Actions, Navigation, loaded Tasks (max 12) and Needs you (max 8) groups, loaded-only note with actual loaded count, active item; no server search.",
  },
  {
    name: "palette-tasks-query",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "palette-query",
    query: "timeline",
    description:
      "Command palette filtered by 'timeline': bounded task matches from loaded tasks only (no API), action/nav matching, empty groups omitted, loaded-only note unchanged.",
  },
  {
    name: "palette-empty",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "palette-query",
    query: "zzz-no-such-command-999",
    description:
      "Command palette no-match state: honest empty message ('No loaded commands/tasks match …'), zero fake rows, no API calls.",
  },
  {
    name: "palette-sections",
    actor: "carol",
    taskKey: "s4Run01",
    capture: "viewport",
    wait: "workspace",
    prepare: "palette-sections",
    description:
      "Command palette opened inside a RUNNING workspace and scrolled to the Workbench sections group (13 items: 4 tabs + 9 sub-targets incl. handoff), alongside Actions/Navigation/Tasks/Needs; selecting a section scrolls/focuses the section.",
  },
  {
    name: "palette-loaded-200",
    actor: "carol",
    view: "in-progress",
    capture: "viewport",
    wait: "tasks",
    prepare: "palette-loaded-200",
    description:
      "Command palette after loading 232 tasks via Load more (approver-queue project list for carol): loaded-only note reports the actual loaded count (232 loaded) and task results stay bounded (max 12, hard cap 30), with no per-task API fan-out.",
  },
  {
    name: "needs-dock",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "needs-dock",
    description:
      "Needs-you dock opened from #consolePendingIndicator (text/count preserved): rows from the server overview queue (title, business kind, remaining, creator/task), Review only — no one-click approve — and View all Needs you.",
  },
  {
    name: "needs-dock-empty",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "needs-dock-empty",
    description:
      "Needs-you dock empty state with a route-mocked empty overview queue, rendered in the active lang/theme (en/zh, light/dark): honest empty copy, no fake rows, View all remains available.",
  },
  {
    name: "needs-dock-error",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "needs-dock-error",
    description:
      "Needs-you dock error state with a route-mocked 503 overview, rendered in the active lang/theme (en/zh, light/dark): error alert + Retry, no fabricated rows; no auto-write.",
  },
  {
    name: "shortcuts-help",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "shortcuts-help",
    description:
      "Keyboard shortcuts/help dialog opened from #consoleHelpButton or '?': actual shortcut rows (Ctrl/⌘+K, ?, Esc, g n/p/d/t/o/s/a/e), 1.2s g-sequence note, focus trap and close.",
  },
  {
    name: "workbench-nav",
    actor: "carol",
    taskKey: "s4Run01",
    capture: "full",
    wait: "workspace",
    description:
      "Native RUNNING workspace with the new #consoleWorkbenchNav: 11 section items (Overview…Takeover) after the workspace header, subtle inline horizontal-scroll nav (scrolls with content at ≤640px), no content hidden; 5s refresh preserves state.",
  },
  {
    name: "workbench-nav-jump",
    actor: "carol",
    taskKey: "s4Run01",
    capture: "viewport",
    wait: "workspace",
    prepare: "nav-jump",
    description:
      "Workbench nav jump to Steer: section scrolled into view, target heading focused, aria-current/data-active on the Steer item; no content hidden or reset.",
  },
  {
    name: "preflight-n1",
    actor: "carol",
    taskKey: "pendingMaker",
    approvalKey: "pendingMaker",
    capture: "full",
    wait: "approval",
    description:
      "Approval detail preflight for N=1 FINAL pending (task-6 / approval-4): state/quorum required 1·recorded 0·remaining 1, positive choice Accept, veto note, eligibility, short boundDigest, server-revalidate note; advisory only, no fake next state.",
  },
  {
    name: "preflight-n2-zero",
    actor: "carol",
    taskKey: "pendingQuorumZero",
    approvalKey: "pendingQuorumZero",
    capture: "full",
    wait: "approval",
    description:
      "Approval detail preflight for N=2 FINAL quorum 0/2 (task-7 / approval-5): required 2·recorded 0·remaining 2, positive choice Accept, veto wording for non-positive choices under quorum policy.",
  },
  {
    name: "preflight-n2-partial",
    actor: "carol",
    taskKey: "s4PartialQuorum",
    approvalKey: "s4PartialQuorum",
    capture: "full",
    wait: "approval",
    description:
      "Approval detail preflight for N=2 FINAL partially approved 1/2 (Stage 4 s4PartialQuorum, erin ACCEPT recorded): required 2·recorded 1·remaining 1, carol eligible, positive choice Accept, veto wording.",
  },
  {
    name: "preflight-self",
    actor: "carol",
    taskKey: "s4SelfMaker",
    approvalKey: "s4SelfMaker",
    capture: "full",
    wait: "approval",
    description:
      "Approval detail preflight for self/maker-checker (Stage 4 s4SelfMaker; carol is creator + approver): eligibility self_blocked, self warning, positive choice Accept, no claim that carol can decide.",
  },
  {
    name: "preflight-expired",
    actor: "carol",
    taskKey: "finalExpired",
    approvalKey: "finalExpired",
    capture: "full",
    wait: "approval",
    description:
      "Approval detail preflight for an EXPIRED FINAL approval (task-5 / approval-3): effective state expired, non-executable/expired eligibility, no positive action claimed, server remains authority.",
  },
  {
    name: "preflight-decided",
    actor: "carol",
    taskKey: "steerCorrecting",
    approvalKey: "steerCorrecting",
    capture: "full",
    wait: "approval",
    description:
      "Approval detail preflight for a DECIDED CORRECTION approval (task-33 / approval-23, choice CORRECT): decided state, already-decided eligibility, no further positive action claimed.",
  },
  {
    name: "preflight-unknown-kind",
    actor: "carol",
    taskKey: "pendingMaker",
    approvalKey: "pendingMaker",
    capture: "full",
    wait: "approval",
    prepare: "preflight-unknown-kind",
    description:
      "Approval detail preflight with a route-mocked unknown kind 'CUSTOM' on approval-4: no positive choice mapped (data-positive-choice=''), honest 'No positive choice is mapped for kind CUSTOM' copy, no fake next state.",
  },
  {
    name: "offline-banner",
    actor: "carol",
    view: "tasks",
    capture: "full",
    wait: "tasks",
    prepare: "offline",
    description:
      "Global #consoleOfflineBanner (role=status) while the browser context is offline: 'Offline — cached shell only; server actions unavailable.'; no fake data, no auto writes; hides again online.",
  },
  {
    name: "legacy-fallback",
    actor: "carol",
    taskKey: "p4Running",
    legacy: true,
    capture: "full",
    wait: "legacy",
    description:
      "Legacy fallback (?legacy=1) on RUNNING task-27: legacy shell with the task control + steer cards for this phase (P4 stop, steer); P6/P3 cards are hidden for RUNNING. All four legacy controls are covered per-phase by R01; no native palette/nav/preflight/offline banner.",
  },
];

export function stage4ScreenUrl(screen, state, { lang = "en", theme = "light" } = {}) {
  const options = { project: "P9", lang, theme };
  if (screen.legacy) options.legacy = "1";
  if (screen.view) options.view = screen.view;
  if (screen.taskKey) options.task = state.tasks[screen.taskKey].taskId;
  if (screen.approvalKey) options.approval = state.tasks[screen.approvalKey].approvalId;
  return urlFor(state, options);
}

export async function waitForStage4Screen(page, screen, { timeout = 30000 } = {}) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate((wait) => {
        const q = (s) => document.querySelector(s);
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
        if (wait === "legacy") {
          return { ready: Boolean(document.body.classList.contains("legacy-mode") && vis(q("#legacyTaskSection"))) };
        }
        if (!vis(q("#consoleRoot")) && !q("#consoleTopbar")) return { ready: false, step: "root" };
        if (wait === "tasks") {
          const rows = document.querySelectorAll("[data-task-row]").length;
          const loading = q("#consoleTaskList") && q("#consoleTaskList").getAttribute("data-loading") === "true";
          return { ready: rows > 0 && !loading && Boolean(q("#consolePendingIndicator")), rows };
        }
        if (wait === "workspace") {
          // Stage 6A: 4-tab workspace replaces #consoleWorkbenchNav.
          const tabs = q("#consoleWorkspaceTabs");
          const activePanel = q('[role="tabpanel"][data-tab-panel]:not([hidden])');
          const overview = q("#consoleWorkbenchOverview");
          if (tabs) {
            return { ready: Boolean(vis(tabs) && activePanel && overview && vis(overview)), nav: true, navKind: "tabs", panels: document.querySelectorAll("[data-tab-panel]").length };
          }
          return { ready: Boolean(vis(overview) && vis(q("#consoleWorkbenchNav"))), nav: Boolean(q("#consoleWorkbenchNav")), navKind: "nav" };
        }
        if (wait === "approval") {
          return { ready: Boolean(q("#consoleApprovalDetail") && q("#consoleApprovalPreflight") && vis(q("#consoleApprovalDetail"))), pre: Boolean(q("#consoleApprovalPreflight")) };
        }
        return { ready: false };
      }, screen.wait || "tasks");
      if (last && last.ready) return last;
    } catch (error) {
      last = { error: String(error) };
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  throw new Error(`stage4 screen wait failed (${screen.name}/${screen.wait}): ${JSON.stringify(last)}`);
}

export async function gotoStage4Screen(page, screen, state, { lang = "en", theme = "light" } = {}) {
  await page.goto(stage4ScreenUrl(screen, state, { lang, theme }), { waitUntil: "domcontentloaded" });
  await waitForStage4Screen(page, screen);
  if (await isStage6a(page)) {
    // Stage 6A: workspace screens open on Goal & Controls, where the P3/P4/steer/
    // takeover + legacy-controls surfaces live (the old nav screens jumped to the
    // steer section). Approval screens auto-open Approvals via ?approval=.
    if (screen.wait === "workspace") await openWorkbenchTab(page, "goal");
    if (screen.wait === "approval") await openWorkbenchTab(page, "approvals");
  }
}

export async function openNeedsDockTrigger(page) {
  // Stage 8: #consolePendingIndicator is a hidden compatibility anchor; the
  // visible trigger is #consoleOpenNeedsDock on the Needs view. From other
  // views invoke the same hidden compatibility control programmatically.
  if (!(await page.locator("#consoleNeedsDock").first().isVisible().catch(() => false))) {
    const visibleBtn = page.locator("#consoleOpenNeedsDock");
    if ((await visibleBtn.count()) && (await visibleBtn.first().isVisible().catch(() => false))) {
      await visibleBtn.first().click();
    } else {
      await page.evaluate(() => { const b = document.querySelector("#consolePendingIndicator"); if (b) b.click(); });
    }
  }
  await page.waitForTimeout(450);
}

export async function openPalette(page) {
  // Stage 8: the palette trigger (#consoleCommandButton) and shortcut help live
  // in the profile/workspace menu. Open the menu first when the item is hidden.
  if (!(await page.locator("#consoleCommandButton").first().isVisible().catch(() => false))) {
    await openProfileMenu(page);
  }
  await page.locator("#consoleCommandButton").click();
  await page.waitForFunction(() => {
    const d = document.querySelector("#consolePalette");
    return Boolean(d && !d.hidden && document.querySelector("#consolePaletteInput"));
  }, null, { timeout: 10000 });
  await page.waitForTimeout(350);
}

export async function loadAllCarolTasks(page, { maxClicks = 8 } = {}) {
  await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length >= 1, null, { timeout: 25000 });
  // The native Load more control renders on in-progress/done list views; the
  // tasks view shows groups but no Load more. Switch to in-progress to page
  // through loaded tasks, then load until hasMore is exhausted.
  const more0 = page.locator("#consoleLoadMore");
  if (!(await more0.count()) || !(await more0.isVisible().catch(() => false))) {
    const progressNav = page.locator('[data-nav="in-progress"]').first();
    if (await progressNav.count()) {
      await progressNav.click();
    } else {
      const url = new URL(page.url());
      url.searchParams.set("view", "in-progress");
      await page.goto(url.toString(), { waitUntil: "domcontentloaded" });
    }
    await page.waitForFunction(() => document.querySelectorAll("[data-task-row]").length >= 1, null, { timeout: 20000 });
    await page.waitForTimeout(600);
  }
  // Fast click sequence: Load more appends pages, but the existing 5s refresh
  // resets the list to its first page, so page through quickly (<5s) to reach
  // the full loaded set; palette/search measurements use that loaded window.
  let clicks = 0;
  while (clicks < maxClicks) {
    const more = page.locator("#consoleLoadMore");
    if (!(await more.count()) || !(await more.isVisible().catch(() => false))) break;
    const before = await page.locator("[data-task-row]").count();
    await more.click();
    await page.waitForFunction(
      (prev) => document.querySelectorAll("[data-task-row]").length !== prev || !document.querySelector("#consoleLoadMore"),
      before,
      { timeout: 6000 }
    ).catch(() => {});
    await page.waitForTimeout(180);
    clicks += 1;
  }
  await page.waitForTimeout(150);
  return { clicks, rows: await page.locator("[data-task-row]").count(), hasMore: (await page.locator("#consoleLoadMore").count()) > 0 && (await page.locator("#consoleLoadMore").isVisible().catch(() => false)) };
}

export async function prepareStage4Screen(page, screen, state, { context = null, lang = "en", theme = "light" } = {}) {
  const prep = screen.prepare;
  if (!prep) return;
  if (prep === "palette") {
    await openPalette(page);
    return;
  }
  if (prep === "palette-sections") {
    await openPalette(page);
    const scrolled = await page.evaluate(() => {
      const list = document.querySelector("#consolePaletteResults");
      const head = document.querySelector('[data-palette-group-head="sections"]');
      if (!list || !head) return { ok: false };
      const lr = list.getBoundingClientRect();
      const hr = head.getBoundingClientRect();
      list.scrollTop += hr.top - lr.top - 8;
      return { ok: true };
    });
    if (!scrolled.ok) throw new Error("palette-sections: sections group missing");
    await page.waitForTimeout(400);
    const visible = await page.evaluate(() => {
      const list = document.querySelector("#consolePaletteResults");
      const head = document.querySelector('[data-palette-group-head="sections"]');
      const items = [...document.querySelectorAll('#consolePaletteResults [data-group="sections"]')];
      if (!list || !head) return { ok: false };
      const lr = list.getBoundingClientRect();
      const hr = head.getBoundingClientRect();
      // Stage 6B: sections group = 4 tabs + 9 sub-targets = 13 items (adds handoff).
      const tabs = items.filter((el) => el.getAttribute("data-kind") === "tab").length;
      const sections = items.filter((el) => el.getAttribute("data-kind") === "section").length;
      return { ok: hr.top >= lr.top - 2 && hr.bottom <= lr.bottom + 2 && items.length === 13 && tabs === 4 && sections === 9, headTop: Math.round(hr.top), listTop: Math.round(lr.top), sections: items.length, tabs, subSections: sections };
    });
    if (!visible.ok) throw new Error(`palette-sections not scrolled into view: ${JSON.stringify(visible)}`);
    return visible;
  }
  if (prep === "palette-query") {
    await openPalette(page);
    await page.locator("#consolePaletteInput").fill(screen.query || "");
    await page.waitForTimeout(450);
    return;
  }
  if (prep === "palette-loaded-200") {
    const info = await loadAllCarolTasks(page);
    await openPalette(page);
    await page.waitForFunction(() => {
      const n = document.querySelector("#consolePaletteNote");
      return Boolean(n && Number(n.getAttribute("data-loaded-count")) >= 200);
    }, null, { timeout: 15000 });
    await page.waitForTimeout(350);
    return info;
  }
  if (prep === "needs-dock") {
    await openNeedsDockTrigger(page);
    await page.waitForFunction(() => {
      const d = document.querySelector("#consoleNeedsDock");
      return Boolean(d && !d.hidden && document.querySelector("#consoleNeedsDockList"));
    }, null, { timeout: 12000 });
    await page.waitForTimeout(400);
    return;
  }
  if (prep === "needs-dock-empty" || prep === "needs-dock-error") {
    // Preserve the active lang/theme (the mocked overview route stays installed
    // across this navigation) so dark/zh/zoom captures and audits run in the
    // configuration they are labelled with.
    await page.goto(stage4ScreenUrl(screen, state, { lang, theme }), { waitUntil: "domcontentloaded" });
    const current = new URL(page.url());
    if (current.searchParams.get("lang") !== lang || current.searchParams.get("theme") !== theme) {
      throw new Error(`dock state prepare config mismatch: want ${lang}/${theme}, got ${current.searchParams.get("lang")}/${current.searchParams.get("theme")}`);
    }
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleRoot") && document.querySelector("#consolePendingIndicator")), null, { timeout: 25000 });
    await page.waitForTimeout(500);
    await openNeedsDockTrigger(page);
    const sel = prep === "needs-dock-empty" ? "#consoleNeedsDockEmpty" : "#consoleNeedsDockError";
    await page.waitForFunction((s) => {
      const d = document.querySelector("#consoleNeedsDock");
      return Boolean(d && !d.hidden && document.querySelector(s));
    }, sel, { timeout: 15000 });
    await page.waitForTimeout(400);
    return { lang, theme };
  }
  if (prep === "shortcuts-help") {
    if (!(await page.locator("#consoleHelpButton").first().isVisible().catch(() => false))) {
      await openProfileMenu(page);
    }
    await page.locator("#consoleHelpButton").click();
    await page.waitForFunction(() => {
      const d = document.querySelector("#consoleShortcutsDialog");
      return Boolean(d && !d.hidden && document.querySelector("[data-shortcut-row]"));
    }, null, { timeout: 10000 });
    await page.waitForTimeout(350);
    return;
  }
  if (prep === "nav-jump") {
    if (await isStage6a(page)) {
      // Stage 6A: palette sub-target selects the containing tab (Goal & Controls)
      // and scrolls/focuses #consoleSteer.
      await openPalette(page);
      await page.locator("#consolePaletteInput").fill("steer");
      await page.waitForTimeout(350);
      const item = page.locator('#consolePaletteResults [data-palette-item][data-kind="section"][data-section-target="consoleSteer"]').first();
      if (await item.count()) await item.click();
      else { await page.keyboard.press("Escape"); await openWorkbenchTab(page, "goal"); }
      await page.waitForFunction(() => Boolean(document.querySelector('#consoleTabPanel-goal:not([hidden]) #consoleSteer')), null, { timeout: 10000 }).catch(() => {});
      await page.waitForTimeout(700);
      return;
    }
    await page.waitForFunction(() => document.querySelectorAll("[data-wb-section-nav]").length >= 11, null, { timeout: 15000 });
    await page.locator('[data-wb-section-nav][data-section-target="consoleSteer"]').click();
    await page.waitForFunction(() => document.querySelector('[data-wb-section-nav][data-section-target="consoleSteer"]')?.getAttribute("aria-current") === "true", null, { timeout: 8000 });
    await page.waitForTimeout(650);
    return;
  }
  if (prep === "preflight-unknown-kind") {
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalPreflight")), null, { timeout: 15000 });
    await page.waitForTimeout(350);
    return;
  }
  if (prep === "offline") {
    await page.waitForFunction(() => Boolean(document.querySelector("#consoleRoot")), null, { timeout: 20000 });
    // Align with the 5s refresh cycle so the brief offline window does not
    // overlap a refresh tick (the existing cycle would fail requests offline).
    await page.waitForResponse((r) => /\/api\/v1\/health$/.test(r.url()), { timeout: 6500 }).catch(() => {});
    await page.waitForTimeout(450);
    if (context) await context.setOffline(true);
    try {
      await page.evaluate(() => window.dispatchEvent(new Event("offline")));
    } catch {}
    await page.waitForFunction(() => {
      const b = document.querySelector("#consoleOfflineBanner");
      return Boolean(b && !b.hidden && b.getBoundingClientRect().height > 0);
    }, null, { timeout: 10000 });
    await page.waitForTimeout(500);
    return;
  }
}
