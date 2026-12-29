/*
 * Stage 6A shared navigation / disclosure / confirm helpers.
 *
 * Used by:
 *  - adapted Stage 1-5 browser checks (only navigation, progressive disclosure
 *    and the shared approval veto confirm dialog are adapted; legacy ?legacy=1
 *    and all DOM IDs/content contracts stay unchanged),
 *  - new Stage 6A checks (run_stage6a_checks.mjs) and Stage 6A metrics.
 *
 * Pinned Stage 6A contract (web task-156):
 *  - #consoleWorkspaceTabs [role=tablist]; tabs #consoleTab-<tab> [role=tab][data-tab];
 *    panels #consoleTabPanel-<tab> [role=tabpanel][data-tab-panel] (hidden toggled);
 *    headings #consoleTabHeading-<tab>; ?tab=overview|approvals|evidence|goal
 *    (overview omitted/default, invalid normalized); Arrow/Home/End + focus heading.
 *  - disclosures: #consoleApprovalPreviewSummary / #consoleReviewNoteSummary /
 *    #consoleOverviewHandoffSummary inside details#consoleApprovalPreviewDetails /
 *    details#consoleReviewNoteDetails / details#consoleOverviewHandoffDetails;
 *    content #consoleApprovalPreview / #consoleReviewNote / #consoleHandoff.
 *  - shared confirm dialog #consoleConfirmDialog (role=alertdialog) for approval
 *    non-positive choices only in 6A: #consoleConfirmCancel[data-confirm-action=cancel],
 *    #consoleConfirmClose, #consoleConfirmSubmit[data-confirm-action=confirm]
 *    (data-confirm-kind, data-choice, data-destructive, data-confirm-verb),
 *    #consoleConfirmReason/Count/Error, #consoleConfirmTarget, #consoleConfirmToggle,
 *    #consoleConfirmError[role=alert][data-code], #consoleConfirmConsequences.
 *  - P4/P6/P3/Hold/steer keep their existing flows in 6A, inside the Goal & Controls tab.
 */
import { assert } from "./harness.mjs";

export const WORKBENCH_TABS = ["overview", "approvals", "evidence", "goal"];
export const TAB_LABELS = {
  en: { overview: "Overview", approvals: "Approvals", evidence: "Evidence & SOP", goal: "Goal & Controls" },
  zh: { overview: "概览", approvals: "审批", evidence: "证据与 SOP", goal: "目标与控制" },
};

// Old inline section -> containing Stage 6A tab.
export const SECTION_TAB = {
  consoleWorkbenchOverview: "overview",
  consoleOverviewSummary: "overview",
  consoleOverviewHandoffDetails: "overview",
  consoleHandoff: "overview",
  consoleHoldArea: "overview",
  consoleHoldForm: "overview",
  consoleApprovals: "approvals",
  consoleApprovalList: "approvals",
  consoleApprovalDetail: "approvals",
  consoleApprovalPreview: "approvals",
  consoleApprovalPreviewDetails: "approvals",
  consoleReviewNote: "approvals",
  consoleReviewNoteDetails: "approvals",
  consoleApprovalPreflight: "approvals",
  consoleApprovalChoices: "approvals",
  consoleApprovalDecisions: "approvals",
  consoleWorkspacePanels: "evidence",
  consoleSopPanel: "evidence",
  consoleEvidencePanel: "evidence",
  consoleActivity: "evidence",
  consoleContextAudit: "evidence",
  consoleGoalRevision: "goal",
  consoleControls: "goal",
  consoleSteer: "goal",
  consoleTakeover: "goal",
};

export const DISCLOSURES = {
  preview: { details: "#consoleApprovalPreviewDetails", summary: "#consoleApprovalPreviewSummary", content: "#consoleApprovalPreview" },
  "review-note": { details: "#consoleReviewNoteDetails", summary: "#consoleReviewNoteSummary", content: "#consoleReviewNote" },
  handoff: { details: "#consoleOverviewHandoffDetails", summary: "#consoleOverviewHandoffSummary", content: "#consoleHandoff" },
};

const CONFIRM = {
  dialog: "#consoleConfirmDialog",
  cancel: "#consoleConfirmCancel",
  close: "#consoleConfirmClose",
  submit: "#consoleConfirmSubmit",
  reason: "#consoleConfirmReason",
  reasonCount: "#consoleConfirmReasonCount",
  reasonError: "#consoleConfirmReasonError",
  target: "#consoleConfirmTarget",
  toggle: "#consoleConfirmToggle",
  error: "#consoleConfirmError",
  title: "#consoleConfirmTitle",
  summary: "#consoleConfirmSummary",
  consequences: "#consoleConfirmConsequences",
};

export async function isStage6a(page) {
  return page.evaluate(() => Boolean(document.querySelector("#consoleWorkspaceTabs") && document.querySelector("[role=tab][data-tab]")));
}

/** Resolve a section id/selector (e.g. "consoleSopPanel" or "#consoleSopPanel") to its tab. */
export function tabForSection(section) {
  const id = String(section || "").replace(/^#/, "");
  if (SECTION_TAB[id]) return SECTION_TAB[id];
  if (/^(consoleTabPanel|consoleTab|consoleTabHeading)-/.test(id)) return id.split("-")[1];
  if (/^consoleOverview/.test(id)) return "overview";
  if (/^consoleApproval|^consoleReviewNote/.test(id)) return "approvals";
  if (/^consoleSop|^consoleEvidence|^consoleActivity|^consoleContext/.test(id)) return "evidence";
  if (/^consoleGoal|^consoleControl|^consoleSteer|^consoleTakeover|^consoleHold/.test(id)) return "goal";
  return null;
}

async function activeTabInfo(page) {
  return page.evaluate(() => {
    const tabs = [...document.querySelectorAll('[role="tab"][data-tab]')];
    const selected = tabs.find((t) => t.getAttribute("aria-selected") === "true");
    const visiblePanels = [...document.querySelectorAll('[data-tab-panel]')].filter((p) => !p.hidden && p.getAttribute("role") === "tabpanel").map((p) => p.getAttribute("data-tab-panel"));
    return { selected: selected?.getAttribute("data-tab") || null, visiblePanels, count: tabs.length };
  });
}

/** Return the currently selected tab, or null on a non-Stage-6A tree. */
export async function currentTab(page) {
  if (!(await isStage6a(page))) return null;
  return (await activeTabInfo(page)).selected;
}

/** Wait until Stage 6A workspace tabs + active panel are ready. Falls back to a generic wait on pre-6A trees. */
export async function waitWorkbenchReady(page, { timeout = 30000 } = {}) {
  if (await isStage6a(page)) {
    await page.waitForFunction(() => {
      const title = document.querySelector("#consoleWorkspaceTitle");
      const tabs = document.querySelectorAll('[role="tab"][data-tab]');
      const panel = document.querySelector('[role="tabpanel"][data-tab-panel]:not([hidden])');
      return Boolean(title && (title.textContent || "").trim() && tabs.length === 4 && panel);
    }, null, { timeout });
    await page.waitForTimeout(250);
    return true;
  }
  await page.waitForFunction(() => {
    const q = (s) => document.querySelector(s);
    const vis = (el) => Boolean(el && !el.closest("[hidden]") && getComputedStyle(el).display !== "none" && el.getBoundingClientRect().height > 0);
    return Boolean(q("#consoleWorkspaceTitle") && vis(q("#consoleWorkbenchOverview")) && vis(q("#consoleApprovals")));
  }, null, { timeout });
  await page.waitForTimeout(250);
  return false;
}

/**
 * Switch to a workbench tab. Click-based by default (so URL/aria/focus behavior is
 * exercised); pass {viaUrl:true} to navigate by ?tab= instead. No-op on pre-6A trees.
 */
export async function openWorkbenchTab(page, tab, { settle = 300, viaUrl = false } = {}) {
  if (!WORKBENCH_TABS.includes(tab)) throw new Error(`unknown workbench tab: ${tab}`);
  if (!(await isStage6a(page))) return false;
  if (viaUrl) {
    const url = new URL(page.url());
    if (tab === "overview") url.searchParams.delete("tab"); else url.searchParams.set("tab", tab);
    await page.goto(url.toString(), { waitUntil: "domcontentloaded" });
    await waitWorkbenchReady(page);
    await page.waitForFunction((t) => {
      const el = document.querySelector(`[data-tab-panel="${t}"]`);
      return Boolean(el && !el.hidden);
    }, tab, { timeout: 15000 });
    await page.waitForTimeout(settle);
    return true;
  }
  const info = await activeTabInfo(page);
  if (info.selected === tab && info.visiblePanels.includes(tab)) return true;
  const tabLoc = page.locator(`#consoleTab-${tab}`).first();
  await tabLoc.waitFor({ state: "visible", timeout: 10000 });
  await tabLoc.click();
  await page.waitForFunction((t) => {
    const el = document.querySelector(`[data-tab-panel="${t}"]`);
    const tabEl = document.querySelector(`#consoleTab-${t}`);
    return Boolean(el && !el.hidden && tabEl && tabEl.getAttribute("aria-selected") === "true");
  }, tab, { timeout: 10000 });
  await page.waitForTimeout(settle);
  return true;
}

/** Make sure the panel containing `section` is active; optionally open a disclosure. */
export async function ensureSection(page, section, { settle = 250, expandHandoff = true } = {}) {
  if (!(await isStage6a(page))) return null;
  const id = String(section || "").replace(/^#/, "");
  if (id === "consoleHandoff" || id === "consoleOverviewHandoffDetails") {
    await openWorkbenchTab(page, "overview", { settle });
    if (expandHandoff) await openDisclosure(page, "handoff");
    return "overview";
  }
  const tab = tabForSection(id);
  if (!tab) return null;
  await openWorkbenchTab(page, tab, { settle });
  return tab;
}

/** Ensure the element is in the active tab and visible (scrolls it into view if needed). */
export async function ensureVisible(page, selector, { settle = 150 } = {}) {
  const loc = page.locator(selector).first();
  if (!(await loc.count())) return false;
  if (!(await loc.isVisible().catch(() => false))) {
    const id = selector.startsWith("#") ? selector.slice(1) : selector;
    await ensureSection(page, id);
  }
  await loc.scrollIntoViewIfNeeded().catch(() => {});
  if (settle) await page.waitForTimeout(settle);
  return true;
}

// ---------------------------------------------------------------------------
// Disclosures (approval preview / review note / overview handoff)
// ---------------------------------------------------------------------------

export async function disclosureOpen(page, kind) {
  const d = DISCLOSURES[kind];
  if (!d) throw new Error(`unknown disclosure: ${kind}`);
  return page.evaluate((sel) => Boolean(document.querySelector(sel)?.open), d.details);
}

export async function openDisclosure(page, kind, { settle = 250 } = {}) {
  const d = DISCLOSURES[kind];
  if (!d) throw new Error(`unknown disclosure: ${kind}`);
  await ensureSection(page, kind === "handoff" ? "consoleOverviewHandoffDetails" : kind === "preview" ? "consoleApprovalPreviewDetails" : "consoleReviewNoteDetails", { expandHandoff: false, settle: 150 });
  // Stage 8: preview/diff lives behind the explicit on-demand Review changes entry.
  if (kind === "preview" && (await page.locator("#consoleReviewChangesToggle").count())) {
    const sectOpen = await page.evaluate(() => { const s = document.querySelector("#consoleReviewChanges"); return Boolean(s && !s.hidden && s.getClientRects().length > 0); });
    if (!sectOpen) {
      await page.locator("#consoleReviewChangesToggle").first().click();
      await page.waitForFunction(() => { const s = document.querySelector("#consoleReviewChanges"); return Boolean(s && !s.hidden && s.getClientRects().length > 0); }, null, { timeout: 8000 }).catch(() => {});
      await page.waitForTimeout(400);
    }
  }
  const open = await disclosureOpen(page, kind);
  if (!open) {
    const summary = page.locator(d.summary).first();
    if (await summary.count()) await summary.click();
    else {
      const det = page.locator(d.details).first();
      if (await det.count()) await det.locator("summary").first().click();
    }
    await page.waitForFunction((sel) => Boolean(document.querySelector(sel)?.open), d.details, { timeout: 8000 }).catch(() => {});
  }
  await page.waitForTimeout(settle);
  return true;
}

export async function closeDisclosure(page, kind, { settle = 150 } = {}) {
  const d = DISCLOSURES[kind];
  if (!d) throw new Error(`unknown disclosure: ${kind}`);
  if (await disclosureOpen(page, kind)) {
    const summary = page.locator(d.summary).first();
    if (await summary.count()) await summary.click();
    await page.waitForFunction((sel) => !document.querySelector(sel)?.open, d.details, { timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(settle);
  }
}

export async function openApprovalPreview(page) { return openDisclosure(page, "preview"); }
export async function openReviewNote(page) { return openDisclosure(page, "review-note"); }
export async function openHandoffDetails(page) { return openDisclosure(page, "handoff"); }

/** Read the open/closed state of all three disclosures. */
export async function disclosureStates(page) {
  return page.evaluate((map) => {
    const out = {};
    for (const [k, d] of Object.entries(map)) out[k] = { open: Boolean(document.querySelector(d.details)?.open), contentVisible: (() => { const el = document.querySelector(d.content); return Boolean(el && el.getClientRects().length > 0); })() };
    return out;
  }, DISCLOSURES);
}

// ---------------------------------------------------------------------------
// Approvals tab selection
// ---------------------------------------------------------------------------

/** Wait until the approval detail has loaded for the given approval id (or any id). */
export async function waitApprovalDetail(page, { approvalId = null, timeout = 15000 } = {}) {
  await openWorkbenchTab(page, "approvals", { settle: 200 });
  await page.waitForFunction((id) => {
    const det = document.querySelector("#consoleApprovalDetail");
    const loading = document.querySelector("#consoleApprovalDetailLoading");
    if (!det || (loading && loading.getClientRects().length > 0)) return false;
    const cur = det.getAttribute("data-approval-id") || "";
    return id ? cur === id : Boolean(cur);
  }, approvalId, { timeout });
  await page.waitForTimeout(200);
}

/** Ensure an approval row is selected (clicks the row's select button if needed). */
export async function ensureApprovalSelected(page, approvalId, { timeout = 15000 } = {}) {
  await openWorkbenchTab(page, "approvals", { settle: 250 });
  const already = await page.evaluate((id) => {
    const d = document.querySelector("#consoleApprovalDetail");
    return Boolean(d && d.getAttribute("data-approval-id") === id);
  }, approvalId);
  if (already) return true;
  const sel = page.locator(`[data-wb-action="select-approval"][data-approval-id="${approvalId}"]`).first();
  const row = page.locator(`[data-approval-row][data-approval-id="${approvalId}"]`).first();
  let target = (await sel.count()) ? sel : row;
  // Stage 8: the approval selector list (#consoleApprovalList) lives inside the default-closed Approval details disclosure.
  if (!(await target.isVisible().catch(() => false)) && (await page.locator("#consoleApprovalDetails").count())) {
    const open = await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalDetails")?.open));
    if (!open) { await page.locator("#consoleApprovalDetails > summary").first().click(); await page.waitForTimeout(450); }
    target = (await sel.count()) ? sel : row;
  }
  await target.waitFor({ state: "visible", timeout: 10000 });
  await target.click();
  await waitApprovalDetail(page, { approvalId, timeout });
  return true;
}

/** Select the first visible approval row (used by the Stage 5/4 tests that only care about a pending detail). */
export async function selectFirstApproval(page) {
  await openWorkbenchTab(page, "approvals", { settle: 250 });
  const row = page.locator("[data-approval-row] [data-wb-action='select-approval'], [data-approval-row]").first();
  if (!(await row.count())) return null;
  await row.click();
  await page.waitForTimeout(400);
  return page.evaluate(() => document.querySelector("#consoleApprovalDetail")?.getAttribute("data-approval-id") || null);
}

// ---------------------------------------------------------------------------
// Shared confirm dialog (approval non-positive choices in Stage 6A)
// ---------------------------------------------------------------------------

export async function confirmDialogVisible(page) {
  return page.evaluate(() => {
    const d = document.querySelector("#consoleConfirmDialog");
    return Boolean(d && d.getClientRects().length > 0 && !d.hidden);
  });
}

export async function waitConfirmDialog(page, { timeout = 8000 } = {}) {
  await page.waitForFunction(() => {
    const d = document.querySelector("#consoleConfirmDialog");
    return Boolean(d && d.getClientRects().length > 0 && !d.hidden);
  }, null, { timeout });
  await page.waitForTimeout(200);
}

export async function waitConfirmClosed(page, { timeout = 15000 } = {}) {
  await page.waitForFunction(() => {
    const d = document.querySelector("#consoleConfirmDialog");
    return !d || d.hidden || d.getClientRects().length === 0;
  }, null, { timeout });
  await page.waitForTimeout(200);
}

/** Read the shared confirm dialog state (role/aria/focus/content/buttons/fields/error). */
export async function readConfirmDialog(page) {
  return page.evaluate(() => {
    const q = (s) => document.querySelector(s);
    const vis = (el) => Boolean(el && !el.hidden && el.getClientRects().length > 0);
    const dlg = q("#consoleConfirmDialog");
    const submit = q("#consoleConfirmSubmit");
    const cancel = q("#consoleConfirmCancel");
    const close = q("#consoleConfirmClose");
    const fields = [...document.querySelectorAll("#consoleConfirmFields input, #consoleConfirmFields textarea, #consoleConfirmFields select")].filter(vis).map((el) => ({ id: el.id, tag: el.tagName.toLowerCase(), required: Boolean(el.required || el.getAttribute("aria-required") === "true"), disabled: Boolean(el.disabled), value: el.value || "", maxlength: el.getAttribute("maxlength"), describedBy: el.getAttribute("aria-describedby") || "" }));
    return {
      exists: Boolean(dlg),
      visible: vis(dlg),
      role: dlg?.getAttribute("role") || "",
      ariaModal: dlg?.getAttribute("aria-modal") || "",
      labelledby: dlg?.getAttribute("aria-labelledby") || "",
      describedby: dlg?.getAttribute("aria-describedby") || "",
      title: (q("#consoleConfirmTitle")?.innerText || "").trim(),
      summary: (q("#consoleConfirmSummary")?.innerText || "").trim(),
      consequences: [...document.querySelectorAll("#consoleConfirmConsequences [data-confirm-consequence]")].map((el) => (el.innerText || "").trim()).filter(Boolean),
      consequenceCount: document.querySelectorAll("#consoleConfirmConsequences [data-confirm-consequence]").length,
      fields,
      focusId: document.activeElement?.id || "",
      focusTag: document.activeElement?.tagName || "",
      focusInside: Boolean(dlg && document.activeElement && dlg.contains(document.activeElement)),
      submit: submit ? { exists: true, visible: vis(submit), disabled: Boolean(submit.disabled || submit.getAttribute("aria-disabled") === "true"), busy: submit.getAttribute("aria-busy") || "", text: (submit.innerText || "").trim(), action: submit.getAttribute("data-confirm-action") || "", kind: submit.getAttribute("data-confirm-kind") || "", choice: submit.getAttribute("data-choice") || "", destructive: submit.getAttribute("data-destructive") || "", verb: submit.getAttribute("data-confirm-verb") || "", cls: typeof submit.className === "string" ? submit.className : "" } : { exists: false },
      cancel: cancel ? { exists: true, visible: vis(cancel), text: (cancel.innerText || "").trim(), action: cancel.getAttribute("data-confirm-action") || "", cls: typeof cancel.className === "string" ? cancel.className : "" } : { exists: false },
      close: close ? { exists: true, visible: vis(close), label: close.getAttribute("aria-label") || (close.innerText || "").trim() } : { exists: false },
      reason: q("#consoleConfirmReason") ? { exists: true, visible: vis(q("#consoleConfirmReason")), value: q("#consoleConfirmReason").value || "", required: Boolean(q("#consoleConfirmReason").required || q("#consoleConfirmReason").getAttribute("aria-required") === "true"), maxlength: q("#consoleConfirmReason").getAttribute("maxlength"), count: (q("#consoleConfirmReasonCount")?.innerText || "").trim() } : { exists: false },
      target: q("#consoleConfirmTarget") ? { exists: true, visible: vis(q("#consoleConfirmTarget")), value: q("#consoleConfirmTarget").value, options: [...q("#consoleConfirmTarget").options].map((o) => o.value) } : { exists: false },
      toggle: q("#consoleConfirmToggle") ? { exists: true, visible: vis(q("#consoleConfirmToggle")), checked: Boolean(q("#consoleConfirmToggle").checked) } : { exists: false },
      error: q("#consoleConfirmError") ? { exists: true, visible: vis(q("#consoleConfirmError")), code: q("#consoleConfirmError").getAttribute("data-code") || "", role: q("#consoleConfirmError").getAttribute("role") || "", text: (q("#consoleConfirmError").innerText || "").trim() } : { exists: false },
      backdrops: [...document.querySelectorAll("[data-overlay-backdrop]")].filter(vis).map((b) => ({ id: b.id, confirm: b.getAttribute("data-confirm-backdrop") || "" })),
      visibleDialogs: [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')].filter(vis).map((d) => d.id),
    };
  });
}

/** Fill optional fields in the shared confirm dialog. */
export async function confirmDialogFill(page, { reason, target, toggle } = {}) {
  if (reason !== undefined) {
    const loc = page.locator(CONFIRM.reason).first();
    await loc.waitFor({ state: "visible", timeout: 5000 });
    await loc.fill(String(reason));
    await page.waitForTimeout(120);
  }
  if (target !== undefined) {
    const loc = page.locator(CONFIRM.target).first();
    if (await loc.count()) await loc.selectOption(String(target));
  }
  if (toggle !== undefined) {
    const loc = page.locator(CONFIRM.toggle).first();
    if (await loc.count()) {
      if (toggle) await loc.check().catch(() => {}); else await loc.uncheck().catch(() => {});
    }
  }
}

/** Click the confirm submit button; optionally wait for the dialog to close. */
export async function confirmDialogSubmit(page, { waitForClose = true, timeout = 20000 } = {}) {
  const loc = page.locator(CONFIRM.submit).first();
  await loc.waitFor({ state: "visible", timeout: 5000 });
  await loc.click();
  if (waitForClose) {
    await Promise.race([
      waitConfirmClosed(page, { timeout }),
      page.waitForFunction(() => Boolean(document.querySelector("#consoleConfirmError") && document.querySelector("#consoleConfirmError").getClientRects().length > 0), null, { timeout }),
    ]);
  }
  await page.waitForTimeout(250);
}

/** Cancel the dialog: via="button" | "escape" | "backdrop" | "close". */
export async function confirmDialogCancel(page, { via = "button", settle = 250 } = {}) {
  if (via === "button") {
    await page.locator(CONFIRM.cancel).first().click();
  } else if (via === "close") {
    await page.locator(CONFIRM.close).first().click();
  } else if (via === "escape") {
    await page.keyboard.press("Escape");
  } else if (via === "backdrop") {
    const back = page.locator("#consoleConfirmBackdrop, [data-confirm-backdrop='true']").first();
    await back.click({ position: { x: 8, y: 8 } });
  } else throw new Error(`unknown cancel via: ${via}`);
  await waitConfirmClosed(page);
  await page.waitForTimeout(settle);
}

/**
 * Open an approval choice (positive or non-positive). Positive choices submit
 * directly; non-positive choices open #consoleConfirmDialog (data-confirm="true").
 * Returns metadata: {choice, openedDialog, confirmAttr, positive, destructive, dialog}.
 */
export async function openApprovalChoice(page, choice, { approvalId = null, fill = null } = {}) {
  if (approvalId) await ensureApprovalSelected(page, approvalId);
  else await openWorkbenchTab(page, "approvals", { settle: 250 });
  let btn = page.locator(`#consoleApprovalChoices [data-wb-action="decide"][data-choice="${choice}"]`).first();
  if (!(await btn.count()) || !(await btn.isVisible().catch(() => false))) {
    // Stage 8: CORRECTION non-positive choices live inside the closed <details id="consoleApprovalOtherChoices">.
    if (await page.locator("#consoleApprovalOtherChoices").count()) {
      const open = await page.evaluate(() => Boolean(document.querySelector("#consoleApprovalOtherChoices")?.open));
      if (!open) {
        const sum = page.locator("#consoleApprovalOtherChoices > summary").first();
        if (await sum.count()) { await sum.click(); await page.waitForTimeout(350); }
      }
      btn = page.locator(`#consoleApprovalOtherChoices [data-wb-action="decide"][data-choice="${choice}"], #consoleApprovalOtherChoices [data-choice="${choice}"]`).first();
    }
  }
  await btn.waitFor({ state: "visible", timeout: 10000 });
  const meta = await btn.evaluate((el) => ({ confirm: el.getAttribute("data-confirm") || "", positive: el.getAttribute("data-positive-choice") || "", destructive: el.getAttribute("data-destructive") || "", disabled: Boolean(el.disabled || el.getAttribute("aria-disabled") === "true"), text: (el.innerText || "").trim() }));
  if (meta.disabled) return { choice, disabled: true, meta, openedDialog: false };
  await btn.click();
  let openedDialog = false;
  try {
    await waitConfirmDialog(page, { timeout: meta.confirm === "true" ? 8000 : 900 });
    openedDialog = true;
  } catch {
    openedDialog = false;
  }
  if (openedDialog && fill) await confirmDialogFill(page, fill);
  return { choice, openedDialog, confirmAttr: meta.confirm, positive: meta.positive, destructive: meta.destructive, meta };
}

/** Convenience: submit a non-positive approval choice through the shared confirm dialog. */
export async function confirmApprovalChoice(page, choice, { approvalId = null, fill = null, waitForClose = true } = {}) {
  const opened = await openApprovalChoice(page, choice, { approvalId, fill });
  assert(opened.openedDialog && !opened.disabled, `approval choice ${choice}: expected shared confirm dialog (data-confirm=${opened.confirmAttr || "unset"})`);
  await confirmDialogSubmit(page, { waitForClose });
  return opened;
}

// ---------------------------------------------------------------------------
// Stage 8 profile/workspace menu helpers (project switch, language, theme)
// ---------------------------------------------------------------------------

/** Open the Stage 8 profile/workspace menu (idempotent). Returns true if the menu is open. */
export async function openProfileMenu(page) {
  const vis = () => page.evaluate(() => { const p = document.querySelector("#consoleProfileMenuPanel"); return Boolean(p && p.getClientRects().length > 0); });
  if (await vis()) return true;
  if (!(await page.locator("#consoleProfileMenuButton").count())) return false;
  await page.locator("#consoleProfileMenuButton").first().click();
  await page.waitForFunction(() => { const p = document.querySelector("#consoleProfileMenuPanel"); return Boolean(p && p.getClientRects().length > 0); }, null, { timeout: 6000 }).catch(() => {});
  await page.waitForTimeout(300);
  return vis();
}

/** Switch project via the Stage 8 profile menu (fallback: visible #consoleProject if exposed). */
export async function switchProject(page, project, { settle = 700 } = {}) {
  const visible = await page.locator("#consoleProject").first().isVisible().catch(() => false);
  if (!visible) await openProfileMenu(page);
  const input = page.locator("#consoleProject").first();
  await input.waitFor({ state: "visible", timeout: 6000 });
  await input.fill(String(project));
  await input.press("Enter");
  await page.waitForTimeout(settle + 500);
  return page.evaluate(() => ({ value: document.querySelector("#consoleProject")?.value || "", url: location.search }));
}

/** Choose language via the Stage 8 profile menu. */
export async function chooseLanguage(page, lang, { settle = 500 } = {}) {
  if (!(await page.locator(`[data-lang-choice="${lang}"]`).first().isVisible().catch(() => false))) await openProfileMenu(page);
  const b = page.locator(`#consoleProfileMenu [data-lang-choice="${lang}"], [data-lang-choice="${lang}"]`).filter({ visible: true }).first();
  await b.click();
  await page.waitForTimeout(settle + 250);
  return page.evaluate(() => ({ lang: document.documentElement.lang, value: document.querySelector("[data-lang-choice][aria-pressed='true']")?.getAttribute("data-lang-choice") || "" }));
}

/** Choose appearance/theme via the Stage 8 profile menu. */
export async function chooseTheme(page, theme, { settle = 500 } = {}) {
  if (!(await page.locator(`[data-theme-choice="${theme}"]`).first().isVisible().catch(() => false))) await openProfileMenu(page);
  const b = page.locator(`#consoleProfileMenu [data-theme-choice="${theme}"], [data-theme-choice="${theme}"]`).filter({ visible: true }).first();
  await b.click();
  await page.waitForTimeout(settle + 250);
  return page.evaluate(() => ({ theme: document.documentElement.dataset.theme || document.documentElement.getAttribute("data-theme") || "", pref: document.documentElement.dataset.themePreference || "", pressed: document.querySelector("[data-theme-choice][aria-pressed='true']")?.getAttribute("data-theme-choice") || "" }));
}

export { CONFIRM as CONFIRM_SELECTORS };
