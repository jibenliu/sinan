/* Stage 6A pure checks: tabs state machine/keyboard/URL, button + field + state
 * helpers, confirm contract/validation/lifecycle, and overlay controller
 * single-dialog/focus rules (DOM-free fakes). */

import assert from "node:assert/strict";
import {
  BUTTON_VARIANTS,
  CONFIRM_DEFAULT_REASON_MAX,
  STATE_KINDS,
  TAB_IDS,
  TABS,
  buttonClasses,
  buttonModel,
  confirmStateReducer,
  createOverlayController,
  fieldDescribedBy,
  fieldIds,
  fieldState,
  nextTabKey,
  normalizeButtonVariant,
  normalizeConfirmOptions,
  normalizeConfirmText,
  normalizeStateKind,
  normalizeTab,
  noticeModel,
  primaryBudget,
  resolveInitialTab,
  tabIndex,
  tabUrlValue,
  tabsDomState,
  trapFocusIndex,
  validateConfirmInput,
} from "../console/core/ui.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); }
}

test("tabs: normalize/resolve/url values follow ?tab= and ?approval= rules", () => {
  assert.deepEqual([...TAB_IDS], ["overview", "approvals", "evidence", "goal"]);
  assert.equal(TABS.length, 4);
  assert.equal(normalizeTab("approvals"), "approvals");
  assert.equal(normalizeTab("EVIDENCE"), "evidence");
  assert.equal(normalizeTab("goal"), "goal");
  assert.equal(normalizeTab(""), "overview");
  assert.equal(normalizeTab("bogus"), "overview");
  assert.equal(normalizeTab(null), "overview");
  // ?approval= (Review/deep link) always wins over ?tab=.
  assert.equal(resolveInitialTab({ tab: "overview", approval: "approval-1" }), "approvals");
  assert.equal(resolveInitialTab({ tab: "evidence", approval: "approval-1" }), "approvals");
  assert.equal(resolveInitialTab({ tab: "evidence", approval: "" }), "evidence");
  assert.equal(resolveInitialTab({ tab: "bogus", approval: "" }), "overview");
  assert.equal(resolveInitialTab({}), "overview");
  // Overview is default and omitted; other tabs set ?tab=.
  assert.equal(tabUrlValue("overview"), "");
  assert.equal(tabUrlValue("approvals"), "approvals");
  assert.equal(tabUrlValue("evidence"), "evidence");
  assert.equal(tabUrlValue("goal"), "goal");
  assert.equal(tabUrlValue("bogus"), "");
  assert.equal(tabIndex("goal"), 3);
  assert.equal(tabIndex("bogus"), 0);
});

test("tabs keyboard: ArrowLeft/Right wrap, Home/End, automatic activation model", () => {
  assert.equal(nextTabKey("overview", "ArrowRight"), "approvals");
  assert.equal(nextTabKey("approvals", "ArrowRight"), "evidence");
  assert.equal(nextTabKey("evidence", "ArrowRight"), "goal");
  assert.equal(nextTabKey("goal", "ArrowRight"), "overview");
  assert.equal(nextTabKey("overview", "ArrowLeft"), "goal");
  assert.equal(nextTabKey("goal", "ArrowDown"), "overview");
  assert.equal(nextTabKey("approvals", "ArrowUp"), "overview");
  assert.equal(nextTabKey("goal", "Home"), "overview");
  assert.equal(nextTabKey("overview", "End"), "goal");
  assert.equal(nextTabKey("evidence", "Tab"), "evidence");
  const state = tabsDomState("evidence", { approval: "" });
  assert.equal(state.selected, "evidence");
  assert.equal(state.urlValue, "evidence");
  assert.equal(state.headingFocusId, "consoleTabHeading-evidence");
  assert.deepEqual(state.tabs.map((tab) => tab.selected), [false, false, true, false]);
  assert.deepEqual(state.tabs.map((tab) => tab.tabindex), ["-1", "-1", "0", "-1"]);
  assert.equal(state.tabs[2].controlsId, "consoleTab-evidence");
  assert.equal(state.panels.evidence.hidden, false);
  assert.equal(state.panels.overview.hidden, true);
  // ?approval= selects approvals even when a different tab was requested.
  assert.equal(tabsDomState("goal", { approval: "approval-9" }).selected, "approvals");
});

test("buttons: canonical classes/variants/sizes/disabled reasons and primary budget", () => {
  assert.deepEqual([...BUTTON_VARIANTS], ["primary", "secondary", "ghost", "danger", "link"]);
  assert.equal(buttonClasses("primary", "md"), "ac-btn ac-btn-primary ac-btn-md");
  assert.equal(buttonClasses("danger", "sm"), "ac-btn ac-btn-danger ac-btn-sm");
  assert.equal(buttonClasses("bogus", "huge"), "ac-btn ac-btn-secondary ac-btn-md");
  assert.equal(normalizeButtonVariant("LINK"), "link");
  const disabled = buttonModel({ label: "Stop", variant: "danger", disabled: true, disabledReason: "No active run" });
  assert.equal(disabled.disabled, true);
  assert.equal(disabled.disabledReason, "No active run");
  assert.equal(disabled.classes, "ac-btn ac-btn-danger ac-btn-md");
  const busy = buttonModel({ label: "Record", variant: "primary", busy: true, busyLabel: "Submitting…" });
  assert.equal(busy.label, "Submitting…");
  assert.equal(busy.ariaBusy, "true");
  assert.equal(busy.disabled, true);
  assert.equal(primaryBudget([{ className: "ac-btn ac-btn-primary" }, { variant: "secondary" }, { classes: "ac-btn ac-btn-primary ac-btn-md" }]), 2);
  assert.equal(primaryBudget([{ variant: "danger" }, { variant: "ghost" }]), 0);
});

test("form fields: ids/describedby/counter/validation state", () => {
  const ids = fieldIds("consoleReviewNoteInput");
  assert.equal(ids.control, "consoleReviewNoteInput");
  assert.equal(ids.hint, "consoleReviewNoteInput-hint");
  assert.equal(ids.error, "consoleReviewNoteInput-error");
  assert.equal(ids.counter, "consoleReviewNoteInput-count");
  assert.equal(fieldDescribedBy(ids, { hint: true, error: true, counter: true }), "consoleReviewNoteInput-hint consoleReviewNoteInput-error consoleReviewNoteInput-count");
  assert.equal(fieldDescribedBy(ids, { hint: true }), "consoleReviewNoteInput-hint");
  const counted = fieldState({ value: "abc", maxLength: 10, required: true });
  assert.equal(counted.counterText, "3 / 10");
  assert.equal(counted.remaining, 7);
  assert.equal(counted.invalid, false);
  const over = fieldState({ value: "12345678901", maxLength: 10 });
  assert.equal(over.value, "1234567890");
  assert.equal(over.length, 10);
  assert.equal(over.errorCode, "TOO_LONG");
  assert.equal(over.invalid, true);
  const req = fieldState({ value: "   ", required: true });
  assert.equal(req.errorCode, "");
  assert.equal(fieldState({ value: "", required: true, error: "Required" }).errorCode, "REQUIRED");
  assert.equal(fieldState({ value: "x", error: "Bad" }).errorCode, "ERROR");
  assert.equal(fieldState({ value: "x", maxLength: 0 }).counterText, "");
});

test("state and notice models: explicit 5 states + role/live/no auto-dismiss", () => {
  assert.deepEqual([...STATE_KINDS], ["loading", "error", "empty", "unavailable", "ready"]);
  assert.equal(normalizeStateKind("ERROR"), "error");
  assert.equal(normalizeStateKind("bogus"), "ready");
  const info = noticeModel({ tone: "info", text: "Saved" });
  assert.equal(info.role, "status");
  assert.equal(info.ariaLive, "polite");
  assert.equal(info.autoDismiss, false);
  const warn = noticeModel({ tone: "warning", text: "Careful" });
  assert.equal(warn.role, "status");
  const err = noticeModel({ tone: "error", text: "Failed" });
  assert.equal(err.role, "alert");
  assert.equal(err.ariaLive, "assertive");
  assert.equal(noticeModel({ tone: "unknown", text: "x" }).tone, "info");
});

test("confirm options: normalize, limits, danger/btn variant, auto focus default", () => {
  const opts = normalizeConfirmOptions({
    title: "  Record Return as a veto?  ",
    summary: "Approval approval-28",
    consequences: [" a ", "", "b", null, "c"],
    confirmLabel: "Record Return",
    cancelLabel: "Cancel",
    danger: true,
    reason: { label: "Reason", required: true, hint: "Why?", maxLength: 99999 },
    target: { label: "Target", options: [{ value: "N10", label: "N10" }, { value: "N11" }], required: true },
    toggle: { label: "I understand", required: true },
    submitAttrs: { "data-confirm-kind": "approval-veto", "data-choice": "RETURN", "bad key": "x", "data-empty": null },
  });
  assert.equal(opts.title, "Record Return as a veto?");
  assert.deepEqual(opts.consequences, ["a", "b", "c"]);
  assert.equal(opts.danger, true);
  assert.equal(opts.variant, "danger");
  assert.equal(opts.initialFocus, "auto");
  assert.equal(opts.reason.required, true);
  assert.equal(opts.reason.maxLength, 4000);
  assert.equal(opts.target.options.length, 2);
  assert.equal(opts.toggle.required, true);
  assert.deepEqual(opts.submitAttrs, { "data-confirm-kind": "approval-veto", "data-choice": "RETURN" });
  const minimal = normalizeConfirmOptions({ title: "T", confirmLabel: "V" });
  assert.equal(minimal.danger, false);
  assert.equal(minimal.variant, "primary");
  assert.equal(minimal.reason, null);
  assert.equal(minimal.target, null);
  assert.equal(minimal.toggle, null);
  assert.equal(CONFIRM_DEFAULT_REASON_MAX, 500);
  // Stage 6B: steer instructions up to 4000 chars are allowed in the dialog.
  const steer = normalizeConfirmOptions({ title: "Steer", confirmLabel: "Send", reason: { required: true, maxLength: 4000 } });
  assert.equal(steer.reason.maxLength, 4000);
  // Veto (6A) has no reason field: consequences say so and body stays unchanged.
  assert.equal(normalizeConfirmOptions({ title: "Veto", confirmLabel: "Record Cancel", danger: true }).reason, null);
});

test("confirm text normalization strips control chars, trims and bounds", () => {
  assert.equal(normalizeConfirmText("  line1\r\nline2\t\u0000\u0007  ", 100).text, "line1\nline2");
  assert.equal(normalizeConfirmText(null, 100).text, "");
  const long = normalizeConfirmText("x".repeat(600), 500);
  assert.equal(long.tooLong, true);
  assert.equal(long.length, 500);
  assert.equal(long.text.length, 500);
  const small = normalizeConfirmText("abcdef", 4);
  assert.equal(small.text, "abcd");
  assert.equal(small.tooLong, true);
  // Default limit applies when omitted.
  assert.equal(normalizeConfirmText("y".repeat(600)).text.length, CONFIRM_DEFAULT_REASON_MAX);
});

test("confirm validation: optional veto, required reason, target, toggle, too long", () => {
  // 6A veto: no fields → always ok, values empty; body carries no reason.
  const veto = validateConfirmInput({ title: "Veto", confirmLabel: "Record", danger: true }, {});
  assert.equal(veto.ok, true);
  assert.deepEqual(veto.values, { reason: "", target: "", toggle: false });
  const missing = validateConfirmInput({ title: "T", confirmLabel: "V", reason: { required: true } }, { reason: "   " });
  assert.equal(missing.ok, false);
  assert.equal(missing.errorCode, "REASON_REQUIRED");
  assert.equal(missing.errorKey, "confirmErrorReasonRequired");
  const optional = validateConfirmInput({ title: "T", confirmLabel: "V", reason: { required: false } }, { reason: "  why  " });
  assert.equal(optional.ok, true);
  assert.equal(optional.values.reason, "why");
  const tooLong = validateConfirmInput({ title: "T", confirmLabel: "V", reason: { required: true, maxLength: 5 } }, { reason: "123456" });
  assert.equal(tooLong.ok, false);
  assert.equal(tooLong.errorCode, "REASON_TOO_LONG");
  const noTarget = validateConfirmInput({ title: "T", confirmLabel: "V", target: { required: true, options: [{ value: "a" }] } }, { target: "b" });
  assert.equal(noTarget.ok, false);
  assert.equal(noTarget.errorCode, "TARGET_REQUIRED");
  const goodTarget = validateConfirmInput({ title: "T", confirmLabel: "V", target: { required: true, options: [{ value: "a" }] } }, { target: "a" });
  assert.equal(goodTarget.ok, true);
  assert.equal(goodTarget.values.target, "a");
  const noToggle = validateConfirmInput({ title: "T", confirmLabel: "V", toggle: { required: true } }, { toggle: false });
  assert.equal(noToggle.ok, false);
  assert.equal(noToggle.errorCode, "TOGGLE_REQUIRED");
  const goodToggle = validateConfirmInput({ title: "T", confirmLabel: "V", toggle: { required: true } }, { toggle: true });
  assert.equal(goodToggle.ok, true);
  assert.equal(goodToggle.values.toggle, true);
});

test("confirm lifecycle reducer: idle → submitting → success/error/stale → closed", () => {
  let state = confirmStateReducer({}, { type: "open", values: { reason: "r", target: "", toggle: false } });
  assert.equal(state.phase, "idle");
  assert.equal(state.busy, false);
  assert.equal(state.values.reason, "r");
  state = confirmStateReducer(state, { type: "submit" });
  assert.equal(state.phase, "submitting");
  assert.equal(state.busy, true);
  const err = confirmStateReducer(state, { type: "error", error: "conflict", errorCode: "CONFLICT", stale: true });
  assert.equal(err.phase, "stale");
  assert.equal(err.busy, false);
  assert.equal(err.stale, true);
  assert.equal(err.error, "conflict");
  assert.equal(err.values.reason, "r");
  const ok = confirmStateReducer(state, { type: "success" });
  assert.equal(ok.phase, "success");
  assert.equal(ok.busy, false);
  assert.equal(ok.error, "");
  const closed = confirmStateReducer(err, { type: "close" });
  assert.equal(closed.phase, "closed");
  assert.equal(closed.stale, false);
  assert.equal(closed.error, "");
});

test("Trap index helper wraps forward/backward and handles empty", () => {
  assert.equal(trapFocusIndex(3, 0, false), 1);
  assert.equal(trapFocusIndex(3, 2, false), 0);
  assert.equal(trapFocusIndex(3, 0, true), 2);
  assert.equal(trapFocusIndex(3, 1, true), 0);
  assert.equal(trapFocusIndex(1, 0, false), 0);
  assert.equal(trapFocusIndex(0, 0, false), -1);
});

test("overlay controller: single active dialog, switch closes previous, close restores", () => {
  const a = { hidden: true };
  const b = { hidden: true };
  const ctrl = createOverlayController({ documentRef: null });
  let aClosed = 0;
  let bClosed = 0;
  ctrl.register("a", {
    dialog: a,
    getPanel: () => null,
    onRequestClose: () => {
      aClosed += 1;
      ctrl.close("a", { restoreFocus: false });
    },
  });
  ctrl.register("b", {
    dialog: b,
    getPanel: () => null,
    onRequestClose: () => {
      bClosed += 1;
      ctrl.close("b", { restoreFocus: false });
    },
  });
  assert.equal(ctrl.open("a", {}), true);
  assert.equal(ctrl.getActive(), "a");
  assert.equal(a.hidden, false);
  // Opening b closes a first (single active dialog, no nesting).
  assert.equal(ctrl.open("b", {}), true);
  assert.equal(aClosed, 1);
  assert.equal(a.hidden, true);
  assert.equal(b.hidden, false);
  assert.equal(ctrl.getActive(), "b");
  assert.equal(ctrl.isOpen("b"), true);
  assert.equal(ctrl.isOpen("a"), false);
  // Escape closes the active dialog through its own close path.
  const ev = { preventDefault() {}, stopPropagation() {} };
  assert.equal(ctrl.handleEscape(ev), true);
  assert.equal(bClosed, 1);
  assert.equal(ctrl.getActive(), "");
  assert.equal(b.hidden, true);
  // No active overlay → Escape/Tab/backdrop are not handled.
  assert.equal(ctrl.handleEscape(ev), false);
  assert.equal(ctrl.handleTab({ key: "Tab" }), false);
  assert.equal(ctrl.handleBackdrop(ev), false);
  // Unknown id is safe.
  assert.equal(ctrl.open("nope", {}), false);
});

test("overlay controller: canClose=false blocks switch/escape/backdrop (in-flight confirm)", () => {
  const busy = { hidden: true };
  const other = { hidden: true };
  const ctrl = createOverlayController({ documentRef: null });
  let closeAttempts = 0;
  ctrl.register("confirm", {
    dialog: busy,
    getPanel: () => null,
    canClose: () => false,
    onRequestClose: () => {
      closeAttempts += 1;
      ctrl.close("confirm", { restoreFocus: false });
    },
  });
  ctrl.register("palette", { dialog: other, getPanel: () => null, onRequestClose: () => ctrl.close("palette", { restoreFocus: false }) });
  assert.equal(ctrl.open("confirm", {}), true);
  assert.equal(ctrl.getActive(), "confirm");
  const ev = { preventDefault() {}, stopPropagation() {} };
  assert.equal(ctrl.handleEscape(ev), true);
  assert.equal(ctrl.getActive(), "confirm");
  assert.equal(closeAttempts, 0);
  assert.equal(ctrl.handleBackdrop(ev), true);
  assert.equal(ctrl.getActive(), "confirm");
  // A new dialog cannot replace an in-flight confirm.
  assert.equal(ctrl.open("palette", {}), false);
  assert.equal(ctrl.getActive(), "confirm");
  assert.equal(other.hidden, true);
  // Once canClose flips true (in-flight finished), Escape closes normally.
  ctrl.get("confirm").canClose = () => true;
  assert.equal(ctrl.handleEscape(ev), true);
  assert.equal(ctrl.getActive(), "");
  assert.equal(busy.hidden, true);
});

if (failures) {
  process.stderr.write(`${failures} Stage 6A UI behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 6A UI behaviour checks passed\n`);
}
