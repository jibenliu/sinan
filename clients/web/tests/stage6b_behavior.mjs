/* Stage 6B pure checks: palette handoff/labels, shared confirm limits for
 * steer/takeover/hold/control, stale/conflict error mapping by status, plain
 * default copy, and 6B i18n coverage. */

import assert from "node:assert/strict";
import {
  PALETTE_MAX_RESULTS,
  PALETTE_MAX_SECTIONS,
  WORKBENCH_PALETTE_SECTIONS,
  buildPaletteModel,
  tabForSectionTarget,
} from "../console/core/control.js";
import {
  controlErrorInfo,
  goalErrorInfo,
  steerErrorInfo,
  takeoverErrorInfo,
} from "../console/core/stage3b.js";
import { mapHoldError } from "../console/core/workbench.js";
import {
  CONFIRM_REASON_MAX_LIMIT,
  normalizeConfirmOptions,
  normalizeConfirmText,
  validateConfirmInput,
} from "../console/core/ui.js";
import { STRINGS } from "../console/core/i18n.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try {
    fn();
  } catch (e) {
    failures += 1;
    process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`);
  }
}

test("palette: 4 tabs + 9 sub-targets incl. handoff, distinct labels, bounded to 31", () => {
  const defs = WORKBENCH_PALETTE_SECTIONS;
  assert.equal(PALETTE_MAX_SECTIONS, 13);
  assert.equal(PALETTE_MAX_RESULTS, 31);
  assert.equal(defs.length, 13);
  assert.equal(defs.filter((d) => d.kind === "tab").length, 4);
  assert.equal(defs.filter((d) => d.kind === "section").length, 9);
  const handoff = defs.find((d) => d.target === "consoleHandoff");
  assert.ok(handoff);
  assert.equal(handoff.tab, "overview");
  assert.equal(handoff.disclosure, "handoff");
  assert.deepEqual(tabForSectionTarget("consoleHandoff"), { tab: "overview", disclosure: "handoff" });
  // Sub-target labels never duplicate a tab label and are unique among themselves.
  const tabLabels = new Set(defs.filter((d) => d.kind === "tab").map((d) => d.labelKey));
  const sectionLabels = defs.filter((d) => d.kind === "section").map((d) => d.labelKey);
  for (const label of sectionLabels) assert.equal(tabLabels.has(label), false, label);
  assert.equal(new Set(sectionLabels).size, sectionLabels.length);
  // Empty-query workspace shows every group including all 13 sections + handoff.
  const model = buildPaletteModel({ query: "", tasks: [], needsRows: [], hasWorkspace: true });
  const sections = model.groups.find((g) => g.id === "sections").items;
  assert.equal(sections.length, 13);
  assert.ok(sections.some((i) => i.kind === "section" && i.sectionTarget === "consoleHandoff" && i.tabTarget === "overview"));
  assert.equal(model.items.length, 27);
  // Loaded tasks/needs still fit under the 31 cap with all sections present.
  const loaded = buildPaletteModel({
    query: "",
    tasks: Array.from({ length: 5 }, (_, i) => ({ taskId: `task-${i + 1}`, title: `Task ${i + 1}`, phase: "RUNNING" })),
    needsRows: Array.from({ length: 5 }, (_, i) => ({ taskId: `task-${i + 1}`, approvalId: `approval-${i + 1}`, title: `Task ${i + 1}`, kind: "CORRECTION" })),
    hasWorkspace: true,
  });
  assert.equal(loaded.items.length, 31);
  assert.equal(loaded.groups.find((g) => g.id === "sections").items.length, 13);
  assert.ok(loaded.items.some((i) => i.kind === "section" && i.sectionTarget === "consoleHandoff"));
});

test("palette i18n labels: tabs vs sub-targets are distinct in en and zh", () => {
  for (const locale of ["en", "zh"]) {
    const dict = STRINGS[locale];
    const defs = WORKBENCH_PALETTE_SECTIONS;
    for (const def of defs) assert.ok(dict[def.labelKey], `${locale} missing ${def.labelKey}`);
    const tabLabels = defs.filter((d) => d.kind === "tab").map((d) => dict[d.labelKey]);
    const sectionLabels = defs.filter((d) => d.kind === "section").map((d) => dict[d.labelKey]);
    for (const label of sectionLabels) assert.equal(tabLabels.includes(label), false, `${locale} duplicate ${label}`);
    assert.equal(new Set(sectionLabels).size, sectionLabels.length);
  }
});

test("confirm: steer instructions allow 4000 chars; required/length validation", () => {
  assert.equal(CONFIRM_REASON_MAX_LIMIT, 4000);
  const steer = normalizeConfirmOptions({
    title: "Send steer?",
    confirmLabel: "Send steer",
    reason: { label: "Instruction (max 4000)", required: true, maxLength: 4000, value: "abc" },
  });
  assert.equal(steer.reason.maxLength, 4000);
  assert.equal(steer.reason.required, true);
  const ok = validateConfirmInput(steer, { reason: "x".repeat(4000) });
  assert.equal(ok.ok, true);
  assert.equal(ok.values.reason.length, 4000);
  const empty = validateConfirmInput(steer, { reason: "   " });
  assert.equal(empty.ok, false);
  assert.equal(empty.errorCode, "REASON_REQUIRED");
  const long = validateConfirmInput(steer, { reason: "x".repeat(4001) });
  assert.equal(long.ok, false);
  assert.equal(long.errorCode, "REASON_TOO_LONG");
  // Clamping still caps at the raised limit.
  const clamped = normalizeConfirmOptions({ title: "T", confirmLabel: "V", reason: { maxLength: 99999 } });
  assert.equal(clamped.reason.maxLength, 4000);
  assert.equal(normalizeConfirmText("x".repeat(4001), 4000).tooLong, true);
});

test("confirm: takeover target keeps node metadata + required reason; hold reason optional", () => {
  const takeover = normalizeConfirmOptions({
    title: "Take over run?",
    confirmLabel: "Takeover run",
    target: {
      label: "Target node",
      required: true,
      value: "",
      options: [
        { value: "", label: "Same node", nodeId: "N10", online: true },
        { value: "N11", label: "Target N11", nodeId: "N11", online: true },
        { value: "N3", label: "Target N3", nodeId: "N3", online: false, disabled: true },
      ],
    },
    reason: { label: "Takeover reason (max 1000)", required: true, maxLength: 1000, value: "manual takeover" },
  });
  assert.equal(takeover.target.options.length, 3);
  assert.equal(takeover.target.options[1].nodeId, "N11");
  assert.equal(takeover.target.options[1].online, true);
  assert.equal(takeover.target.options[2].disabled, true);
  assert.equal(takeover.target.required, true);
  assert.equal(takeover.reason.required, true);
  assert.equal(takeover.reason.value, "manual takeover");
  const same = validateConfirmInput(takeover, { target: "", reason: "manual takeover" });
  assert.equal(same.ok, true);
  assert.equal(same.values.target, "");
  const cross = validateConfirmInput(takeover, { target: "N11", reason: "manual takeover" });
  assert.equal(cross.ok, true);
  assert.equal(cross.values.target, "N11");
  const badTarget = validateConfirmInput(takeover, { target: "N99", reason: "manual takeover" });
  assert.equal(badTarget.ok, false);
  assert.equal(badTarget.errorCode, "TARGET_REQUIRED");
  const noReason = validateConfirmInput(takeover, { target: "N11", reason: "" });
  assert.equal(noReason.ok, false);
  assert.equal(noReason.errorCode, "REASON_REQUIRED");
  const hold = normalizeConfirmOptions({ title: "Hold?", confirmLabel: "Hold task", reason: { label: "Hold reason (optional)", required: false, maxLength: 200, value: "manual policy hold" } });
  assert.equal(hold.reason.required, false);
  assert.equal(validateConfirmInput(hold, { reason: "" }).ok, true);
  const control = normalizeConfirmOptions({ title: "Stop?", confirmLabel: "Request stop", reason: { required: false, maxLength: 240, value: "web client: request stop" } });
  assert.equal(validateConfirmInput(control, { reason: "" }).ok, true);
});

test("error mapping: status 409/412 conflicts map to stale/refresh for all writes", () => {
  const conflict = { status: 409, code: null, message: "HTTP 409: conflict" };
  const c = controlErrorInfo(conflict);
  assert.equal(c.refresh, true);
  assert.equal(c.key, "wbControlErrorConflict");
  const g = goalErrorInfo(conflict);
  assert.equal(g.refresh, true);
  assert.equal(g.key, "wbGoalErrorConflict");
  const s = steerErrorInfo(conflict);
  assert.equal(s.refresh, true);
  assert.equal(s.key, "wbSteerErrorConflict");
  const tk = takeoverErrorInfo(conflict);
  assert.equal(tk.refresh, true);
  assert.equal(tk.key, "wbTakeoverErrorConflict");
  const h = mapHoldError(conflict);
  assert.equal(h.refresh, true);
  assert.equal(h.key, "wbHoldErrorConflict");
  // Real server code shape keeps the specific keys/refresh flags.
  assert.equal(controlErrorInfo({ status: 409, code: "CONTROL_IN_PROGRESS", message: "busy" }).refresh, true);
  assert.equal(controlErrorInfo({ status: 409, code: "CONTROL_NOT_RETRYABLE", message: "no" }).key, "wbControlErrorNotRetryable");
  assert.equal(goalErrorInfo({ status: 409, code: "GOAL_VERSION_CONFLICT", message: "stale" }).key, "wbGoalErrorVersion");
  assert.equal(steerErrorInfo({ status: 409, code: "STEER_IN_PROGRESS", message: "busy" }).refresh, true);
  assert.equal(takeoverErrorInfo({ status: 409, code: "TARGET_NODE_UNAVAILABLE", message: "gone" }).refreshNodes, true);
  // Non-stale errors do not trigger a refresh.
  assert.equal(controlErrorInfo({ status: 400, code: "INVALID_REQUEST", message: "bad" }).refresh, false);
  assert.equal(goalErrorInfo({ status: 403, code: "FORBIDDEN", message: "no" }).refresh, false);
  assert.equal(steerErrorInfo({ status: 403, code: "FORBIDDEN", message: "no" }).refresh, false);
  assert.equal(takeoverErrorInfo({ status: 403, code: "FORBIDDEN", message: "no" }).refresh, false);
});

test("default copy: no internal codes (P3/P4/P6/A1/A2/A3/Q2/Q6/Q9/Q10) in plain notes/titles", () => {
  const codePattern = /\b(P3|P4|P6|A1|A2|A3|Q2|Q6|Q9|Q10)\b/;
  const keys = [
    "wbGoalTitle", "wbGoalNote", "wbGoalUnavailable", "goalUnavailablePhase", "goalComposerHint",
    "wbControlsTitle", "wbControlsNote", "wbControlsNone", "wbControlsUnavailable",
    "wbSteerTitle", "wbSteerNote", "wbSteerUnavailable",
    "wbTakeoverTitle", "wbTakeoverNote", "wbTakeoverUnavailable",
    "wbHoldLegend", "wbHoldNote", "wbHoldUnavailable",
    "wbActivityNote", "wbContextNote",
    "sopTitleContractNote", "sopAdvisoryNote", "evidenceContextNote",
    "confirmGoalConsequence1", "confirmControlConsequenceStop", "confirmControlConsequenceCancel",
    "confirmSteerConsequence1", "confirmTakeoverConsequence2", "confirmHoldConsequence1",
  ];
  for (const locale of ["en", "zh"]) {
    for (const key of keys) {
      const value = STRINGS[locale][key];
      assert.equal(typeof value, "string", `${locale} missing ${key}`);
      assert.equal(codePattern.test(value), false, `${locale}.${key} leaks code: ${value}`);
    }
  }
});

test("deep-link copy: task-only and approval deep links are distinct in both locales", () => {
  for (const locale of ["en", "zh"]) {
    const task = STRINGS[locale].workspaceDeepLinkTaskNotice;
    const approval = STRINGS[locale].workspaceDeepLinkNotice;
    assert.equal(typeof task, "string");
    assert.equal(typeof approval, "string");
    assert.notEqual(task, approval);
    assert.equal(/approval|审批/i.test(task), false, `${locale} task notice mentions approval`);
    assert.equal(/pinned|固定/i.test(task), false, `${locale} task notice claims pinned approval`);
    assert.equal(/approval|审批/i.test(approval), true, `${locale} approval notice lacks approval`);
    assert.equal(/pinned|固定/i.test(approval), true, `${locale} approval notice lacks pinned`);
  }
});

test("6B i18n coverage: summary/confirm/state keys exist in en and zh", () => {
  const keys = [
    "confirmGoalTitle", "confirmGoalVerb", "confirmGoalDiffTitle", "confirmGoalReasonEcho",
    "confirmHoldTitle", "confirmHoldVerb", "confirmHoldReasonLabel",
    "confirmControlTitle", "confirmControlVerbStop", "confirmControlVerbCancel", "confirmControlVerbReplan",
    "confirmControlVerbRetryStop", "confirmControlVerbRetryCancel", "confirmControlReasonLabel",
    "confirmControlReasonDefaultHint", "confirmControlConsequenceShared", "confirmControlConsequenceStop",
    "confirmControlConsequenceCancel", "confirmControlConsequenceReplan", "confirmControlConsequenceRetry",
    "confirmSteerTitle", "confirmSteerVerb", "confirmSteerInstructionLabel", "confirmSteerInstructionHint",
    "confirmSteerEcho", "confirmSteerConsequence1", "confirmSteerConsequence2",
    "confirmTakeoverTitle", "confirmTakeoverVerb", "confirmTakeoverTargetLabel", "confirmTakeoverTargetHint",
    "confirmTakeoverReasonLabel", "confirmTakeoverReasonHint", "confirmTakeoverSameOption",
    "confirmTakeoverConsequence1", "confirmTakeoverConsequence2", "confirmTakeoverConsequence3",
    "confirmTakeoverConsequence4", "confirmTakeoverModeSame", "confirmTakeoverModeCross",
    "sopGatesSummaryTitle", "sopGatesSummaryNone", "sopGatesAll", "sopContextSummary", "sopRefsSummary",
    "sopActionsSummary", "sopStageExitsSummary", "sopCurrentStageLabel",
    "evidenceSummaryNeedsAttention", "evidenceSummaryAllClear", "evidencePassSummary", "evidencePassNone",
    "evidenceCountsLabel", "evidenceBundle",
    "activityLatestSummary", "activityShowAll", "activityShowAllHint",
    "contextCountSummary", "contextLatestSummary", "contextShowAll", "contextShowAllHint",
    "goalAdvancedClauses", "goalAdvancedHint", "goalComposerTitle", "goalComposerHint",
    "goalCurrentSummaryTitle", "goalSubmitHint", "goalUnavailablePhase", "goalReasonEcho",
    "wbSteerSubmitHint", "wbTakeoverSubmitHint", "wbControlSubmitHint", "wbHoldSubmitHint",
    "wbTakeoverTargetsAvailable", "wbControlsNone", "wbSteerNone", "wbTakeoverNone", "wbGoalNone",
  ];
  for (const key of keys) {
    for (const locale of ["en", "zh"]) {
      const value = STRINGS[locale][key];
      assert.equal(typeof value, "string", `${locale} missing ${key}`);
      assert.ok(value.length > 0, `${locale} empty ${key}`);
    }
  }
});

if (failures) {
  process.stderr.write(`${failures} Stage 6B behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 6B behaviour checks passed\n`);
}
