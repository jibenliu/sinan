/* Stage 8 pure checks: default approver view helpers (human countdown, choice
 * partition/reachability, title/status keys, change summary, blocked reason,
 * reviewer position, Review-changes entry predicate). No DOM/network/storage. */
import assert from "node:assert/strict";
import {
  POSITIVE_CHOICE_BY_KIND,
  approvalDefaultHeading,
  approverPositionKey,
  changeSummaryParts,
  defaultBlockedReasonKey,
  defaultChoiceLabelKey,
  hasReviewableChanges,
  humanCountdownParts,
  humanCountdownPartsFromDeadline,
  isNonEmptyChoiceSet,
  partitionApprovalChoices,
} from "../console/core/defaultview.js";

const tests = [];
let failures = 0;
function test(name, fn) { tests.push(name); try { fn(); } catch (e) { failures += 1; process.stderr.write(`not ok - ${name}\n${e.stack || e}\n`); } }

test("human countdown: human minutes/hours, no raw seconds", () => {
  assert.deepEqual(humanCountdownParts(844), { kind: "minutes", count: 14 });
  assert.deepEqual(humanCountdownParts(845), { kind: "minutes", count: 14 });
  assert.deepEqual(humanCountdownParts(59), { kind: "ltmin", count: 0 });
  assert.deepEqual(humanCountdownParts(60), { kind: "minutes", count: 1 });
  assert.deepEqual(humanCountdownParts(89), { kind: "minutes", count: 1 });
  assert.deepEqual(humanCountdownParts(90), { kind: "minutes", count: 2 });
  assert.deepEqual(humanCountdownParts(3600), { kind: "hours", count: 1 });
  assert.deepEqual(humanCountdownParts(5400), { kind: "hours", count: 2 });
  assert.deepEqual(humanCountdownParts(0), { kind: "expired", count: 0 });
  assert.deepEqual(humanCountdownParts(-5), { kind: "expired", count: 0 });
  assert.deepEqual(humanCountdownParts(undefined), { kind: "expired", count: 0 });
  const now = 1_000_000;
  assert.deepEqual(humanCountdownPartsFromDeadline(now + 844_000, now), { kind: "minutes", count: 14 });
  assert.deepEqual(humanCountdownPartsFromDeadline(0, now), { kind: "none", count: 0 });
});

test("choice partition: CORRECTION 4 reachable (primary + Other choices)", () => {
  const plan = partitionApprovalChoices(["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"], "CORRECTION");
  assert.deepEqual(plan.all, ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]);
  assert.deepEqual(plan.primary, ["CORRECT"]);
  assert.deepEqual(plan.secondary, []);
  assert.deepEqual(plan.other, ["REPLAN", "REQUEST_REVISION", "CANCEL"]);
  assert.equal(plan.primary.length + plan.secondary.length + plan.other.length, 4);
  assert.deepEqual(plan.all.slice().sort(), [...plan.primary, ...plan.secondary, ...plan.other].sort());
  assert.equal(isNonEmptyChoiceSet(plan), true);
});

test("choice partition: FINAL 2 reachable (ACCEPT primary, RETURN direct secondary)", () => {
  const plan = partitionApprovalChoices(["ACCEPT", "RETURN"], "FINAL");
  assert.deepEqual(plan.primary, ["ACCEPT"]);
  assert.deepEqual(plan.secondary, ["RETURN"]);
  assert.deepEqual(plan.other, []);
  assert.equal(plan.primary.length + plan.secondary.length + plan.other.length, 2);
  assert.equal(POSITIVE_CHOICE_BY_KIND.FINAL, "ACCEPT");
  assert.equal(POSITIVE_CHOICE_BY_KIND.CORRECTION, "CORRECT");
});

test("choice partition: server order preserved, unknown/duplicate choices deduped, no invention", () => {
  const plan = partitionApprovalChoices(["cancel", " correct ", "CANCEL", "UNKNOWN_X"], "CORRECTION");
  assert.deepEqual(plan.all, ["CANCEL", "CORRECT", "UNKNOWN_X"]);
  assert.deepEqual(plan.primary, ["CORRECT"]);
  assert.deepEqual(plan.other, ["CANCEL", "UNKNOWN_X"]);
  // No server choice → no primary invented.
  const empty = partitionApprovalChoices([], "CORRECTION");
  assert.deepEqual(empty, { all: [], primary: [], secondary: [], other: [] });
  assert.equal(isNonEmptyChoiceSet(empty), false);
});

test("choice partition: cannot decide → no available choice", () => {
  const denied = partitionApprovalChoices(["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"], "CORRECTION", { canDecide: false });
  assert.deepEqual(denied.all, ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"]);
  assert.deepEqual(denied.primary, []);
  assert.deepEqual(denied.secondary, []);
  assert.deepEqual(denied.other, []);
  assert.equal(isNonEmptyChoiceSet(denied), false);
});

test("human title/status keys map kind+state (no raw enums)", () => {
  assert.deepEqual(approvalDefaultHeading({ kind: "CORRECTION", effectiveState: "PENDING" }), { titleKey: "wbApprovalTitleCorrection", statusKey: "wbApprovalStatusWaiting", tone: "waiting" });
  assert.deepEqual(approvalDefaultHeading({ kind: "FINAL", effectiveState: "PENDING" }), { titleKey: "wbApprovalTitleFinal", statusKey: "wbApprovalStatusWaiting", tone: "waiting" });
  assert.equal(approvalDefaultHeading({ kind: "CORRECTION", effectiveState: "DECIDED" }).titleKey, "wbApprovalTitleDecided");
  assert.equal(approvalDefaultHeading({ kind: "FINAL", effectiveState: "DECIDED" }).titleKey, "wbApprovalTitleDecided");
  assert.equal(approvalDefaultHeading({ kind: "CORRECTION", effectiveState: "EXPIRED" }).titleKey, "wbApprovalTitleExpired");
  assert.equal(approvalDefaultHeading({}).titleKey, "wbApprovalTitleOther");
});

test("change summary: normalized preview files/+A−D aggregated without fabrication", () => {
  const ok = changeSummaryParts({ status: "ok", preview: { files: [{}, {}, {}], additions: 6, deletions: 2 } });
  assert.deepEqual(ok, { hasPreview: true, malformed: false, files: 3, additions: 6, deletions: 2 });
  const fallback = changeSummaryParts({ files: [{ additions: 4, deletions: 1 }, { additions: 2, deletions: 1 }] });
  assert.equal(fallback.files, 2);
  assert.equal(fallback.additions, 6);
  assert.equal(fallback.deletions, 2);
  assert.equal(hasReviewableChanges({ status: "ok", preview: { files: [{}], additions: 1, deletions: 0 } }), true);
  const none = changeSummaryParts({ status: "none" });
  assert.deepEqual(none, { hasPreview: false, malformed: false, files: 0, additions: 0, deletions: 0 });
  assert.equal(hasReviewableChanges({ status: "none" }), false);
  const malformed = changeSummaryParts({ status: "malformed" });
  assert.equal(malformed.malformed, true);
  assert.equal(malformed.hasPreview, false);
  // wbApprovalPreviewFor() shape: no preview → none, valid → aggregated.
  assert.deepEqual(changeSummaryParts({ hasPreview: false, normalized: null }), { hasPreview: false, malformed: false, files: 0, additions: 0, deletions: 0 });
  assert.deepEqual(changeSummaryParts({ hasPreview: true, normalized: { status: "ok", preview: { files: [{}, {}], additions: 3, deletions: 1 } } }), { hasPreview: true, malformed: false, files: 2, additions: 3, deletions: 1 });
});

test("blocked reason: one human line per unavailable state", () => {
  assert.equal(defaultBlockedReasonKey({ canDecide: true, effectiveState: "PENDING" }), "");
  assert.equal(defaultBlockedReasonKey({ canDecide: false, effectiveState: "DECIDED" }), "wbDefaultBlockedDecided");
  assert.equal(defaultBlockedReasonKey({ canDecide: false, effectiveState: "EXPIRED" }), "wbDefaultBlockedExpired");
  assert.equal(defaultBlockedReasonKey({ canDecide: false, effectiveState: "PENDING", selfApproval: true }), "wbDefaultBlockedSelf");
  assert.equal(defaultBlockedReasonKey({ canDecide: false, effectiveState: "PENDING", actorAlreadyDecided: true }), "wbDefaultBlockedAlready");
  assert.equal(defaultBlockedReasonKey({ canDecide: false, effectiveState: "PENDING", executable: false }), "wbDefaultBlockedNotExecutable");
  assert.equal(defaultBlockedReasonKey({ canDecide: false, effectiveState: "PENDING", executable: true }), "wbDefaultBlockedNotEligible");
  assert.equal(defaultBlockedReasonKey(null), "wbDefaultBlockedUnavailable");
});

test("reviewer position: creator blocked, eligible approver, unavailable", () => {
  assert.equal(approverPositionKey({ canDecide: true, makerChecker: true, selfApproval: false }, { actor: "carol", creator: "alice" }), "wbDefaultWhoApprover");
  assert.equal(approverPositionKey({ canDecide: true, makerChecker: false, selfApproval: false }, { actor: "carol", creator: "alice" }), "wbDefaultWhoCanDecide");
  assert.equal(approverPositionKey({ canDecide: false, makerChecker: true, selfApproval: true }, { actor: "alice", creator: "alice" }), "wbDefaultWhoCreator");
  assert.equal(approverPositionKey({ canDecide: false, makerChecker: false, selfApproval: false }, { actor: "carol", creator: "alice" }), "wbDefaultWhoUnavailable");
  assert.equal(approverPositionKey(null), "");
  // No implicit authority: maker-checker false does not mean creator is approver.
});

test("choice label keys exist for all six choices and do not alter API values", () => {
  const expected = {
    CORRECT: "wbChoiceCorrect", ACCEPT: "wbChoiceAccept", RETURN: "wbChoiceReturn",
    REPLAN: "wbChoiceReplan", REQUEST_REVISION: "wbChoiceRequestRevision", CANCEL: "wbChoiceCancel",
  };
  for (const [choice, key] of Object.entries(expected)) assert.equal(defaultChoiceLabelKey(choice), key);
  assert.equal(defaultChoiceLabelKey("cancel"), "wbChoiceCancel");
  assert.equal(defaultChoiceLabelKey("REJECT"), "wbChoiceReject" === "wbChoiceReject" ? "" : "");
  assert.equal(defaultChoiceLabelKey(""), "");
});

if (failures) { process.stderr.write(`${failures} Stage 8 behaviour check(s) failed\n`); process.exitCode = 1; }
else process.stdout.write(`${tests.length} Stage 8 behaviour checks passed\n`);
