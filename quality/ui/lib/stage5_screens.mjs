/*
 * Stage 5A screenshot / audit screen matrix + navigation helpers.
 * Contract pinned with web-dev (task-149): text-first review note
 * (#consoleReviewNote) in approval detail + Stage 4 P2 fixes
 * (#consolePendingIndicator[data-unavailable], blocked preflight
 * [data-preflight-item="no-decision"], modifier/Escape shortcut gating).
 *
 * Fixture: quality/ui/run_fixture.py --stage5 (234 real-API tasks; Stage 4
 * 233 + reviewA1 pending A1 CORRECTION with preview diff).
 */
import { urlFor } from "./harness.mjs";
import { STAGE4_CAPTURE_CONFIGS } from "./stage4_screens.mjs";
import { isStage6a, openWorkbenchTab, openDisclosure } from "./stage6a_nav.mjs";

export const STAGE5_CAPTURE_CONFIGS = STAGE4_CAPTURE_CONFIGS;

export const STAGE5_SCREENS = [
  {
    name: "review-a1-preview",
    actor: "carol",
    taskKey: "reviewA1",
    approvalKey: "reviewA1",
    capture: "full",
    wait: "approval",
    prepare: "review-a1-preview",
    description:
      "Pending A1 CORRECTION (reviewA1 task-234 / approval-28, WAITING_DECISION, N=2 0/2, goal v2) approval detail: file diff preview (web/index.html, web/styles.css, src/app.js) followed by the text-first review note section (#consoleReviewNote) with honest no-persistence/no-A3-reason copy, file-ref buttons, line-ref controls, Copy note, Use in goal revision reason (P3 eligible), and Use in steer instruction (unavailable while WAITING_DECISION).",
  },
  {
    name: "review-a1-note",
    actor: "carol",
    taskKey: "reviewA1",
    approvalKey: "reviewA1",
    capture: "full",
    wait: "approval",
    prepare: "review-note",
    description:
      "Review note with text + three references: web/index.html (file button), src/app.js (file button) and web/styles.css:41 (line input + Add path:Lx ref); counter, refs list with remove buttons, Copy/Use actions enabled; nothing stored or submitted.",
  },
  {
    name: "review-p3-applied",
    actor: "carol",
    taskKey: "reviewA1",
    approvalKey: "reviewA1",
    capture: "full",
    wait: "approval",
    prepare: "review-p3",
    description:
      "After 'Use in goal revision reason' on reviewA1 (WAITING_DECISION, P3 eligible): composed note + References appended to the P3 goal revision reason draft (#consoleGoalReason), goal section revealed/focused, marked dirty, and NOT submitted/compiled (no POST).",
  },
  {
    name: "review-p3-unavailable",
    actor: "carol",
    taskKey: "p6Acceptance",
    approvalKey: "p6Acceptance",
    capture: "full",
    wait: "approval",
    prepare: "review-note-unavailable",
    description:
      "A2/FINAL AWAITING_ACCEPTANCE (p6Acceptance task-36 / approval-25): review note composer still allows text + Copy, while 'Use in goal revision reason' and 'Use in steer instruction' are disabled with phase/eligibility hints (P3 unavailable; steer unavailable).",
  },
  {
    name: "review-decided",
    actor: "carol",
    taskKey: "steerCorrecting",
    approvalKey: "steerCorrecting",
    capture: "full",
    wait: "approval",
    prepare: "review-note-decided",
    description:
      "DECIDED CORRECTION approval (steerCorrecting task-33 / approval-23, choice CORRECT) on a CORRECTING task: review note composer remains editable with Copy available; Use in steer instruction is enabled (CORRECTING + active run/epoch) while Use in goal revision reason is disabled with phase hint; decided state is not re-opened and no fake annotation is created.",
  },
  {
    name: "review-expired",
    actor: "carol",
    taskKey: "finalExpired",
    approvalKey: "finalExpired",
    capture: "full",
    wait: "approval",
    prepare: "review-note-expired",
    description:
      "EXPIRED FINAL approval (finalExpired task-5 / approval-3): review note composer remains editable/Copyable for the expired approval record; P3/steer disabled with explanation; no decision or persistence claimed.",
  },
  {
    name: "p2-queue-unavailable",
    actor: "carol",
    view: "tasks",
    capture: "viewport",
    wait: "tasks",
    prepare: "queue-unavailable",
    description:
      "Stage 8 default IA: overview request returns 503 with no cached data — the single topbar 'Needs you (0)' link (#consoleTopbarNeeds) stays visible; opening Needs shows #consoleNeedsSectionError 'Queue unavailable' / '队列不可用' (state unavailable, count '—', Retry; not 'Nothing waiting'); the Needs dock still reports the error with Retry (covered in checks); task list itself remains usable. Legacy #consolePendingIndicator is a hidden compatibility node.",
  },
  {
    name: "p2-preflight-self",
    actor: "carol",
    taskKey: "s4SelfMaker",
    approvalKey: "s4SelfMaker",
    capture: "full",
    wait: "approval",
    description:
      "Stage 4 P2 fix — blocked preflight for self/maker-checker (s4SelfMaker): positive-choice and veto lines are hidden; [data-preflight-item='no-decision'] shows 'No decision can be recorded now: …'; state/quorum/eligibility/bound-digest/revalidate remain; data-decidable='false'.",
  },
  {
    name: "p2-preflight-expired",
    actor: "carol",
    taskKey: "finalExpired",
    approvalKey: "finalExpired",
    capture: "full",
    wait: "approval",
    description:
      "Stage 4 P2 fix — blocked preflight for an EXPIRED FINAL approval: no positive/veto lines; 'No decision can be recorded now: …' with expired reason; eligibility/state/bound-digest/revalidate retained.",
  },
  {
    name: "p2-preflight-decided",
    actor: "carol",
    taskKey: "steerCorrecting",
    approvalKey: "steerCorrecting",
    capture: "full",
    wait: "approval",
    description:
      "Stage 4 P2 fix — blocked preflight for a DECIDED CORRECTION approval: no positive/veto lines; 'No decision can be recorded now: …' with already-decided reason; decided state remains authoritative.",
  },
  {
    name: "p2-preflight-unknown",
    actor: "carol",
    taskKey: "pendingMaker",
    approvalKey: "pendingMaker",
    capture: "full",
    wait: "approval",
    prepare: "preflight-unknown-kind",
    description:
      "Unknown kind CUSTOM (route-mocked on approval-4): no positive choice mapped (no positive line; data-positive-choice=''), veto wording remains (decidable approval), data-decidable='true'; no fake next state.",
  },
  {
    name: "p2-preflight-n1",
    actor: "carol",
    taskKey: "pendingMaker",
    approvalKey: "pendingMaker",
    capture: "full",
    wait: "approval",
    description:
      "Decidable N=1 FINAL pending (pendingMaker task-6 / approval-4) unchanged after the P2 fix: state/quorum required 1·recorded 0·remaining 1, positive choice Accept, veto note, eligibility, short boundDigest, server-revalidate note; data-decidable='true'.",
  },
  {
    name: "p2-preflight-n2-partial",
    actor: "carol",
    taskKey: "s4PartialQuorum",
    approvalKey: "s4PartialQuorum",
    capture: "full",
    wait: "approval",
    description:
      "Decidable N=2 FINAL partially approved 1/2 (s4PartialQuorum, erin ACCEPT recorded) unchanged: required 2·recorded 1·remaining 1, carol eligible, positive choice Accept, veto wording; data-decidable='true'.",
  },
];

export function stage5ScreenUrl(screen, state, { lang = "en", theme = "light" } = {}) {
  const options = { project: "P9", lang, theme };
  if (screen.view) options.view = screen.view;
  if (screen.taskKey) options.task = state.tasks[screen.taskKey].taskId;
  if (screen.approvalKey) options.approval = state.tasks[screen.approvalKey].approvalId;
  return urlFor(state, options);
}

const REVIEW_NOTE_TEXT = "Review: verify the updated footer copy and spacing before accepting.";
const GOAL_NOTE_TEXT = "Review: request CORRECT with footer copy and styles verified before acceptance.";

async function installRoutes(page, screen) {
  if (screen.prepare === "queue-unavailable") {
    await page.route("**/api/v1/projects/P9/overview", async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ code: "UNAVAILABLE", message: "Overview temporarily unavailable (simulated)" }),
      });
    });
  } else if (screen.prepare === "preflight-unknown-kind") {
    const state = screen._state;
    await page.route(`**/api/v1/approvals/${state.tasks.pendingMaker.approvalId}`, async (route) => {
      if (route.request().method() !== "GET") return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      body.kind = "CUSTOM";
      await route.fulfill({ response, body: JSON.stringify(body) });
    });
  }
}

async function waitForBase(page, screen, timeout = 30000) {
  const deadline = Date.now() + timeout;
  let last = null;
  while (Date.now() < deadline) {
    try {
      last = await page.evaluate((wait) => {
        const q = (s) => document.querySelector(s);
        const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
        if (!vis(q("#consoleRoot")) && !q("#consoleTopbar")) return { ready: false, step: "root" };
        if (wait === "tasks") {
          const indicator = q("#consolePendingIndicator");
          const rows = document.querySelectorAll("[data-task-row]").length;
          return { ready: Boolean(indicator && rows > 0), rows, indicator: indicator?.getAttribute("data-unavailable") || null };
        }
        if (wait === "approval") {
          return {
            ready: Boolean(vis(q("#consoleApprovalDetail")) && q("#consoleApprovalPreflight") && q("#consoleApprovalDetail").getAttribute("data-approval-id")),
            note: Boolean(q("#consoleReviewNote")),
          };
        }
        return { ready: false };
      }, screen.wait || "tasks");
      if (last && last.ready) return last;
    } catch (error) {
      last = { error: String(error) };
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  throw new Error(`stage5 screen wait failed (${screen.name}/${screen.wait}): ${JSON.stringify(last)}`);
}

export async function gotoStage5Screen(page, screen, state, { lang = "en", theme = "light" } = {}) {
  screen._state = state;
  await installRoutes(page, screen);
  await page.goto(stage5ScreenUrl(screen, state, { lang, theme }), { waitUntil: "domcontentloaded" });
  await waitForBase(page, screen);
  await page.waitForTimeout(300);
  // Stage 6A: approval detail lives in the Approvals tab; preview and review
  // note are collapsed disclosures. Review/preflight screens open the tab and
  // the disclosures their Stage 5A descriptions/checks cover.
  if (await isStage6a(page)) {
    const prep = screen.prepare || "";
    const name = screen.name || "";
    if (screen.approvalKey || /preflight|review|approval/.test(name) || /preflight|review/.test(prep)) {
      await openWorkbenchTab(page, "approvals");
      if (/^review/.test(prep) || /^review/.test(name)) {
        await openDisclosure(page, "preview").catch(() => {});
        await openDisclosure(page, "review-note").catch(() => {});
      }
    }
  }
}

async function fillNote(page, text) {
  const input = page.locator("#consoleReviewNoteInput");
  await input.waitFor({ state: "visible", timeout: 15000 });
  await input.fill(text);
  await page.waitForTimeout(200);
}

async function addFileRef(page, path) {
  const button = page.locator(`#consoleReviewNoteFiles button[data-review-file][data-path="${path}"]`).first();
  await button.waitFor({ state: "visible", timeout: 10000 });
  await button.click();
  await page.waitForTimeout(150);
}

async function addLineRef(page, path, line) {
  const select = page.locator("#consoleReviewNoteFileSelect");
  await select.waitFor({ state: "visible", timeout: 10000 });
  await select.selectOption(path);
  await page.locator("#consoleReviewNoteLine").fill(String(line));
  await page.locator("#consoleReviewNoteAddRef").click();
  await page.waitForTimeout(200);
}

export async function prepareStage5Screen(page, screen, state, { lang = "en", theme = "light" } = {}) {
  const prep = screen.prepare;
  if (!prep) return;
  if (prep === "queue-unavailable") {
    await page.waitForFunction(() => {
      const el = document.querySelector("#consolePendingIndicator");
      return Boolean(el && el.getAttribute("data-unavailable") === "true");
    }, null, { timeout: 15000 });
    await page.waitForTimeout(500);
    return;
  }
  // All review/preflight preparations start from a loaded approval detail.
  await page.waitForFunction(() => Boolean(document.querySelector("#consoleApprovalDetail") && document.querySelector("#consoleApprovalPreflight")), null, { timeout: 20000 });
  await page.waitForTimeout(350);
  if (prep === "preflight-unknown-kind") return;
  // Stage 6A: review note + preview are collapsed disclosures inside Approvals.
  if (await isStage6a(page)) {
    await openWorkbenchTab(page, "approvals");
    await openDisclosure(page, "preview").catch(() => {});
    await openDisclosure(page, "review-note").catch(() => {});
  }
  if (prep === "review-a1-preview") {
    await page.locator("#consoleReviewNote").waitFor({ state: "visible", timeout: 12000 });
    await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteFiles button[data-review-file]").length === 3, null, { timeout: 10000 });
    await page.waitForTimeout(300);
    return;
  }
  if (prep === "review-note" || prep === "review-p3") {
    const note = prep === "review-p3" ? GOAL_NOTE_TEXT : REVIEW_NOTE_TEXT;
    await fillNote(page, note);
    await addFileRef(page, "web/index.html");
    if (prep === "review-p3") {
      await addLineRef(page, "web/styles.css", 41);
      await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length === 2, null, { timeout: 8000 });
      await page.locator("#consoleReviewNoteUseGoal").click();
      await page.waitForFunction(() => {
        const r = document.querySelector("#consoleGoalReason");
        const v = String(r?.value || "");
        return Boolean(r && v.includes("web/index.html") && /References|引用/.test(v));
      }, null, { timeout: 12000 });
      await page.waitForTimeout(500);
      return;
    }
    await addFileRef(page, "src/app.js");
    await addLineRef(page, "web/styles.css", 41);
    await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length === 3, null, { timeout: 8000 });
    await page.waitForTimeout(250);
    return;
  }
  if (prep === "review-note-unavailable") {
    await fillNote(page, REVIEW_NOTE_TEXT);
    await addFileRef(page, "web/index.html");
    await page.waitForFunction(() => document.querySelectorAll("#consoleReviewNoteRefs [data-review-ref]").length === 1, null, { timeout: 8000 });
    await page.waitForTimeout(250);
    return;
  }
  if (prep === "review-note-decided" || prep === "review-note-expired") {
    await fillNote(page, REVIEW_NOTE_TEXT);
    await page.waitForTimeout(300);
    return;
  }
  throw new Error(`unknown stage5 prepare: ${prep}`);
}
