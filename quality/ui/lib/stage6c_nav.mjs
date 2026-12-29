/*
 * Stage 6C shared navigation / disclosure / confirm helpers.
 *
 * Builds on the Stage 6A primitives (tabs, approval preview/review-note/handoff
 * disclosures, shared #consoleConfirmDialog) and adds Stage 6C helpers pinned
 * against web task-159:
 *  - Evidence/SOP compact disclosures (gates/context/refs/actions/evidence pass/
 *    activity all/context all),
 *  - Goal advanced clause editor (details#consoleGoalAdvancedClauses) and JSON
 *    drawer (details#consoleGoalJsonDrawer),
 *  - server write actions routed through the shared #consoleConfirmDialog:
 *    P4 controls, Hold, Steer, Takeover, Goal revision (approval positive choices
 *    stay direct; approval veto uses the same dialog),
 *  - readers for unavailable one-liners (zero forms/controls).
 */
import { assert } from "./harness.mjs";
import {
  CONFIRM_SELECTORS as CONFIRM,
  confirmDialogFill,
  confirmDialogSubmit,
  confirmDialogCancel,
  waitConfirmDialog,
  waitConfirmClosed,
  readConfirmDialog,
  openWorkbenchTab,
  waitWorkbenchReady,
} from "./stage6a_nav.mjs";

export * from "./stage6a_nav.mjs";
export { confirmDialogFill, confirmDialogSubmit, confirmDialogCancel, waitConfirmDialog, waitConfirmClosed, readConfirmDialog, CONFIRM };

/** Stage 6C disclosures (pinned against web task-159). */
export const DISCLOSURES_6B = {
  goalAdvanced: { details: "#consoleGoalAdvancedClauses", summary: "#consoleGoalAdvancedClauses > summary", content: "#consoleGoalAllowRows" },
  goalJson: { details: "#consoleGoalJsonDrawer", summary: "#consoleGoalJsonDrawer > summary", content: "#consoleGoalJson" },
  sopGates: { details: "#consoleSopGatesDetails", summary: "#consoleSopGatesDetails > summary", content: "#consoleSopGates" },
  sopContext: { details: "#consoleSopContextDetails", summary: "#consoleSopContextDetails > summary", content: "#consoleSopContext" },
  sopRefs: { details: "#consoleSopRefsDetails", summary: "#consoleSopRefsDetails > summary", content: "#consoleSopEvidenceRefs" },
  sopActions: { details: "#consoleSopActionsDetails", summary: "#consoleSopActionsDetails > summary", content: "#consoleSopActions" },
  evidencePass: { details: "#consoleEvidencePassDetails", summary: "#consoleEvidencePassDetails > summary", content: "#consoleEvidencePassAssertions" },
  activityAll: { details: "#consoleActivityAllDetails", summary: "#consoleActivityAllDetails > summary", content: "#consoleActivityAllList" },
  contextAll: { details: "#consoleContextAllDetails", summary: "#consoleContextAllDetails > summary", content: "#consoleContextAllList" },
};

/** Pinned eligible write-action buttons (Goal & Controls) and their confirm kind. */
export const WRITE_ACTIONS = {
  "p4-stop": { sel: "#consoleControlStop", kind: "control-command", controlKind: "REQUEST_STOP" },
  "p4-cancel": { sel: "#consoleControlCancel", kind: "control-command", controlKind: "CANCEL_RUN" },
  "p4-replan": { sel: "#consoleControlReplan", kind: "control-command", controlKind: "REQUEST_REPLAN" },
  "p4-retry-stop": { sel: "#consoleControlRetryStop", kind: "control-command", controlKind: "REQUEST_STOP", retry: true },
  "p4-retry-cancel": { sel: "#consoleControlRetryCancel", kind: "control-command", controlKind: "CANCEL_RUN", retry: true },
  hold: { sel: "#consoleHoldButton", kind: "hold" },
  steer: { sel: "#consoleSteerSend", kind: "steer" },
  takeover: { sel: "#consoleTakeoverReview", kind: "takeover" },
  goal: { sel: "#consoleGoalSubmit", kind: "goal-revision" },
};

export async function isStage6b(page) {
  return page.evaluate(() => Boolean(
    document.querySelector("#consoleSopGateSummary") ||
    document.querySelector("#consoleEvidenceAssertionCounts") ||
    document.querySelector("#consoleGoalCompileButton") ||
    document.querySelector("#consoleGoalAdvancedClauses") ||
    document.querySelector("#consoleConfirmContent")
  ));
}

/** Generic <details> disclosure state/open/close. */
export async function detailsState(page, detailsSel) {
  return page.evaluate((sel) => {
    const d = document.querySelector(sel);
    return {
      exists: Boolean(d),
      open: Boolean(d?.open),
      summary: (d?.querySelector(":scope > summary")?.innerText || "").replace(/\s+/g, " ").trim(),
      contentVisible: Boolean(d?.open && d.querySelector(":scope > :not(summary)") && d.querySelector(":scope > :not(summary)").getClientRects().length > 0),
    };
  }, detailsSel);
}

export async function openDetails(page, detailsSel, { summarySel = null, settle = 250 } = {}) {
  const st = await detailsState(page, detailsSel);
  if (!st.exists) throw new Error(`disclosure not found: ${detailsSel}`);
  if (!st.open) {
    let clicked = false;
    if (summarySel) {
      const loc = page.locator(summarySel).first();
      if (await loc.count()) { await loc.click(); clicked = true; }
    }
    if (!clicked) {
      const sum = page.locator(`${detailsSel} > summary`).first();
      if (await sum.count()) await sum.click();
      else throw new Error(`no summary for disclosure ${detailsSel}`);
    }
    await page.waitForFunction((sel) => Boolean(document.querySelector(sel)?.open), detailsSel, { timeout: 8000 }).catch(() => {});
  }
  await page.waitForTimeout(settle);
  return detailsState(page, detailsSel);
}

export async function closeDetails(page, detailsSel, { settle = 180 } = {}) {
  const st = await detailsState(page, detailsSel);
  if (st.exists && st.open) {
    const sum = page.locator(`${detailsSel} > summary`).first();
    if (await sum.count()) await sum.click();
    await page.waitForFunction((sel) => !document.querySelector(sel)?.open, detailsSel, { timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(settle);
  }
  return detailsState(page, detailsSel);
}

/** Open a named 6B disclosure while ensuring its tab is active. */
export async function openDetails6b(page, kind, { settle = 250 } = {}) {
  const d = DISCLOSURES_6B[kind];
  if (!d) throw new Error(`unknown 6B disclosure: ${kind}`);
  const tab = /^goal/.test(kind) ? "goal" : "evidence";
  await openWorkbenchTab(page, tab, { settle: 200 });
  return openDetails(page, d.details, { summarySel: d.summary, settle });
}

/** Open the Goal advanced clause editor / JSON drawer. */
export async function openGoalAdvanced(page) { return openDetails6b(page, "goalAdvanced"); }
export async function openGoalJson(page) { return openDetails6b(page, "goalJson"); }

/** Fill fields inside the shared confirm dialog for each 6B write action. */
export async function fillConfirmFields(page, fields = {}) {
  if (!fields || !Object.keys(fields).length) return;
  if (fields.reason !== undefined) {
    const loc = page.locator("#consoleConfirmReason").first();
    await loc.waitFor({ state: "visible", timeout: 5000 });
    await loc.fill(String(fields.reason));
    await page.waitForTimeout(100);
  }
  if (fields.target !== undefined) {
    const loc = page.locator("#consoleConfirmTarget").first();
    if (await loc.count()) { await loc.selectOption(String(fields.target)); await page.waitForTimeout(100); }
  }
  if (fields.toggle !== undefined) {
    const loc = page.locator("#consoleConfirmToggle").first();
    if (await loc.count()) { if (fields.toggle) await loc.check().catch(() => {}); else await loc.uncheck().catch(() => {}); }
  }
}

/** Read the shared confirm dialog plus 6B action-specific content. */
export async function readConfirmDialog6b(page) {
  const base = await readConfirmDialog(page);
  const extra = await page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const norm = (el) => (el?.innerText || "").replace(/\s+/g, " ").trim();
    const dlg = q("#consoleConfirmDialog");
    return {
      content: q("#consoleConfirmContent") ? { exists: true, visible: Boolean(q("#consoleConfirmContent").getClientRects().length > 0), text: norm(q("#consoleConfirmContent")).slice(0, 400) } : { exists: false, visible: false, text: "" },
      goalDiff: q("#consoleConfirmGoalDiff") ? { exists: true, visible: Boolean(q("#consoleConfirmGoalDiff").getClientRects().length > 0), text: norm(q("#consoleConfirmGoalDiff")).slice(0, 400) } : null,
      goalReasonEcho: q("#consoleConfirmGoalReasonEcho") ? norm(q("#consoleConfirmGoalReasonEcho")) : null,
      controlText: q("#consoleConfirmControlText") ? norm(q("#consoleConfirmControlText")) : null,
      takeoverText: q("#consoleConfirmTakeoverText") ? norm(q("#consoleConfirmTakeoverText")) : null,
      steerText: q("#consoleConfirmSteerText") ? norm(q("#consoleConfirmSteerText")) : null,
      fieldLabels: [...document.querySelectorAll("#consoleConfirmFields label")].filter((l) => l.getClientRects().length > 0).map((l) => ({ for: l.getAttribute("for") || "", text: norm(l).slice(0, 60) })),
      fieldsAll: [...document.querySelectorAll("#consoleConfirmFields input, #consoleConfirmFields textarea, #consoleConfirmFields select")].filter((el) => el.getClientRects().length > 0).map((el) => ({ id: el.id, tag: el.tagName.toLowerCase(), type: el.getAttribute("type") || "", required: Boolean(el.required || el.getAttribute("aria-required") === "true"), value: el.value || "", maxlength: el.getAttribute("maxlength"), disabled: Boolean(el.disabled), ariaLabel: el.getAttribute("aria-label") || "", describedBy: el.getAttribute("aria-describedby") || "", cls: typeof el.className === "string" ? el.className : "" })),
      fieldsCls: (q("#consoleConfirmFields")?.querySelector(".ac-field") ? true : false),
    };
  });
  return { ...base, ...extra };
}

/**
 * Open a 6B write action's shared confirm dialog (without submitting).
 * Ensures the Goal tab is active and optionally fills fields.
 */
export async function openWriteConfirm(page, actionKey, { fill = null, settle = 200, timeout = 10000 } = {}) {
  const action = typeof actionKey === "string" ? WRITE_ACTIONS[actionKey] : actionKey;
  if (!action) throw new Error(`unknown 6B write action: ${JSON.stringify(actionKey)}`);
  await openWorkbenchTab(page, "goal", { settle: 200 });
  const btn = page.locator(action.sel).first();
  await btn.waitFor({ state: "visible", timeout: 10000 });
  await btn.scrollIntoViewIfNeeded().catch(() => {});
  const meta = await btn.evaluate((el) => ({ text: (el.innerText || "").trim(), action: el.getAttribute("data-wb-action") || "", disabled: Boolean(el.disabled || el.getAttribute("aria-disabled") === "true"), cls: typeof el.className === "string" ? el.className : "", destructive: el.getAttribute("data-destructive") || "" }));
  if (meta.disabled) return { actionKey, action, opened: false, disabled: true, meta };
  await btn.click();
  let opened = true;
  try { await waitConfirmDialog(page, { timeout }); } catch { opened = false; }
  if (opened && fill) await fillConfirmFields(page, fill);
  if (opened) await page.waitForTimeout(settle);
  return { actionKey, action, opened, meta, dialog: opened ? await readConfirmDialog6b(page) : null };
}

/** Open + submit a 6B write action through the shared confirm dialog. */
export async function submitWriteConfirm(page, actionKey, { fill = null, waitForClose = true, timeout = 20000 } = {}) {
  const opened = await openWriteConfirm(page, actionKey, { fill });
  if (!opened.opened) return { ...opened, submitted: false };
  await confirmDialogSubmit(page, { waitForClose, timeout });
  return { ...opened, submitted: true };
}

/**
 * Read unavailable capability sections: one-line reason, zero forms/controls.
 * IDs pinned against web task-159.
 */
export async function readUnavailableSections(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const qa = (s) => [...document.querySelectorAll(s)];
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && el.hidden !== true && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden" && el.getBoundingClientRect().height > 0);
    const norm = (s) => String(s || "").replace(/\s+/g, " ").trim();
    const map = {
      consoleGoalRevision: "#consoleGoalRevisionUnavailable",
      consoleControls: "#consoleControlsUnavailable",
      consoleSteer: "#consoleSteerUnavailable",
      consoleTakeover: "#consoleTakeoverUnavailable, #consoleTakeoverInProgress",
      consoleHoldArea: "#consoleHoldUnavailable",
    };
    const out = {};
    for (const [id, unavailSel] of Object.entries(map)) {
      const sec = q("#" + id);
      if (!sec) { out[id] = { exists: false }; continue; }
      const unavailEls = qa(unavailSel).filter((el) => sec.contains(el) || el.id === unavailSel.replace("#", ""));
      const unavailEl = unavailEls.find((el) => vis(el)) || unavailEls[0] || null;
      const fields = qa('input:not([type="hidden"]), select, textarea').filter((x) => vis(x) && sec.contains(x));
      const buttons = qa('button, [role="button"], a[href]').filter((b) => vis(b) && sec.contains(b));
      out[id] = {
        exists: true,
        visibleInTab: vis(sec),
        available: sec.getAttribute("data-available"),
        phase: sec.getAttribute("data-phase"),
        text: norm(sec.innerText).slice(0, 320),
        hasUnavailableEl: Boolean(unavailEl && vis(unavailEl)),
        unavailableText: unavailEl ? norm(unavailEl.innerText).slice(0, 260) : "",
        unavailableElId: unavailEl?.id || "",
        fields: fields.length,
        editableFields: fields.filter((x) => !x.disabled && x.getAttribute("aria-disabled") !== "true").length,
        buttons: buttons.map((b) => ({ id: b.id || "", text: norm(b.innerText).slice(0, 60), disabled: Boolean(b.disabled || b.getAttribute("aria-disabled") === "true"), primary: /ac-btn-primary/.test(typeof b.className === "string" ? b.className : ""), cls: typeof b.className === "string" ? b.className.slice(0, 60) : "" })),
        buttonCount: buttons.length,
      };
    }
    return out;
  });
}

/** Palette workspace sections (6B: 4 tabs + 9 sub-targets = 13, incl. handoff). */
export async function readPaletteSections(page) {
  return page.evaluate(() => [...document.querySelectorAll("#consolePaletteList [data-palette-section], #consolePaletteList [data-palette-kind='section'], #consolePaletteList [data-section-id]")].map((el) => ({ id: el.getAttribute("data-palette-section") || el.getAttribute("data-section-id") || el.getAttribute("data-target") || "", text: (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80), kind: el.getAttribute("data-palette-kind") || "" })));
}

export { waitWorkbenchReady, openWorkbenchTab, assert };

/** Open the command palette (inside a workspace for the sections group). */
export async function openPalette(page, query = "") {
  await page.locator("#consoleCommandButton").click();
  await page.waitForFunction(() => Boolean(document.querySelector("#consolePalette") && !document.querySelector("#consolePalette").hidden && document.querySelector("#consolePaletteInput")), null, { timeout: 10000 });
  await page.waitForTimeout(300);
  if (query) { await page.locator("#consolePaletteInput").fill(query); await page.waitForTimeout(450); }
  return true;
}
