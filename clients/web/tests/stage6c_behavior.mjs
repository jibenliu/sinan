/* Stage 6C pure checks: domain-aware stale copy, humanized unavailable copy,
 * trimmed confirm copy, Goal current-summary copy, and 6C i18n coverage. */

import assert from "node:assert/strict";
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

const EN = STRINGS.en;
const ZH = STRINGS.zh;

test("stale copy: non-approval says task, approval keeps approval wording", () => {
  const approvalWord = /approval|审批/i;
  for (const [locale, dict] of [["en", EN], ["zh", ZH]]) {
    assert.equal(approvalWord.test(dict.confirmErrorStale), false, `${locale} confirmErrorStale mentions approval`);
    assert.equal(approvalWord.test(dict.confirmErrorRefreshHint), false, `${locale} refresh hint mentions approval`);
    assert.equal(/task|任务/.test(dict.confirmErrorStale), true, `${locale} confirmErrorStale must mention the task`);
    assert.equal(approvalWord.test(dict.confirmErrorStaleApproval), true, `${locale} approval stale copy lacks approval`);
    // Recovery is deduped: the refresh hint is a short statement and does not
    // repeat the "review ... before trying again" sentence.
    assert.equal(/review|查看|审阅|before trying again|后再试/i.test(dict.confirmErrorRefreshHint), false, `${locale} refresh hint duplicates recovery`);
    assert.equal(/review|查看|审阅|before trying again|后再试/i.test(dict.confirmErrorRefreshHintApproval), false, `${locale} approval refresh hint duplicates recovery`);
    assert.match(dict.confirmErrorRefreshHint, /refreshed|刷新/);
  }
  // Conflict/error copy used for non-approval 409/no-code conflicts never says approval.
  for (const key of [
    "wbControlErrorConflict", "wbGoalErrorConflict", "wbSteerErrorConflict",
    "wbTakeoverErrorConflict", "wbHoldErrorConflict", "wbControlConfirmStale",
    "wbTakeoverConfirmStale", "wbGoalStale", "wbControlErrorInProgress",
    "wbSteerErrorInProgress", "wbTakeoverErrorTarget", "wbTakeoverErrorRun",
  ]) {
    for (const [locale, dict] of [["en", EN], ["zh", ZH]]) {
      const value = dict[key];
      assert.equal(typeof value, "string", `${locale} missing ${key}`);
      assert.equal(approvalWord.test(value), false, `${locale}.${key} leaks approval: ${value}`);
    }
  }
  // Approval decision conflict copy may mention approvals (approval domain).
  assert.match(EN.wbErrorConflict, /task|approval/i);
});

test("humanized unavailable one-liners/control states: no uppercase phase codes", () => {
  const phaseCode = /\b(RUNNING|HOLDING|PREPARING|CORRECTING|WAITING_DECISION|AWAITING_ACCEPTANCE|STOPPING|CANCELLED|BLOCKED|DONE|QUEUED)\b/;
  const keys = [
    "wbHoldUnavailable", "wbSteerUnavailable", "wbTakeoverReasonPHASE_NOT_ALLOWED",
    "wbControlStateSTOPPING", "wbControlStateSTOPPING_DEGRADED", "wbControlStateCANCELLED",
    "wbControlStateBLOCKED", "wbControlStateDONE", "wbControlStateQUEUED",
    "wbControlStateWAITING_REPLAN", "wbControlStateNoRun",
  ];
  for (const key of keys) {
    for (const [locale, dict] of [["en", EN], ["zh", ZH]]) {
      const value = dict[key];
      assert.equal(typeof value, "string", `${locale} missing ${key}`);
      assert.equal(phaseCode.test(value), false, `${locale}.${key} leaks phase code: ${value}`);
    }
  }
  // Human-language phase hints remain and the phase placeholder is still used.
  assert.match(EN.wbHoldUnavailable, /running/i);
  assert.match(ZH.wbHoldUnavailable, /运行中/);
  assert.match(EN.wbSteerUnavailable, /preparing, correcting or running/i);
  assert.match(EN.wbTakeoverReasonPHASE_NOT_ALLOWED, /holding, waiting for a decision, or awaiting acceptance/i);
  assert.match(EN.wbTakeoverReasonPHASE_NOT_ALLOWED, /\{phase\}/);
  assert.match(EN.wbControlStateDONE, /no further control actions/i);
  assert.equal(/unavailable/i.test(EN.wbControlStateDONE), false);
  assert.match(EN.wbControlsNone, /No manual controls available/i);
});

test("trimmed confirm copy: no duplicated P4 paragraph, takeover mode, or steer preview", () => {
  // Takeover: one mode statement + distinct consequences; "fork"/"派生" appears once.
  for (const [locale, dict] of [["en", EN], ["zh", ZH]]) {
    for (const key of ["confirmTakeoverModeSame", "confirmTakeoverModeCross"]) {
      assert.equal(/Closes the current run|关闭当前运行/i.test(dict[key]), false, `${locale}.${key} duplicates consequence`);
      assert.equal(/^Mode:|^模式：/.test(dict[key]), false, `${locale}.${key} keeps duplicated "Mode:" prefix`);
    }
    const takeoverCopy = [
      dict.confirmTakeoverModeSame,
      dict.confirmTakeoverConsequence1.replace("{target}", dict.wbTakeoverSameNodeShort),
      dict.confirmTakeoverConsequence2,
      dict.confirmTakeoverConsequence3.replace("{goalVersion}", "1"),
      dict.confirmTakeoverConsequence4,
    ].join(" ");
    assert.equal((takeoverCopy.match(/fork|派生/g) || []).length, 1, `${locale} takeover confirm repeats fork/派生: ${takeoverCopy}`);
    assert.equal(/Same-node use a workspace fork|同节点使用工作区派生/i.test(takeoverCopy), false, `${locale} takeover copy repeats same-node fork in a consequence`);
    assert.match(dict.confirmTakeoverConsequence2, /snapshot|快照/i);
    assert.equal(dict.wbTakeoverSameNodeShort, locale === "en" ? "Same node" : "同节点");
    assert.equal(/Instruction preview|引导预览/i.test(dict.confirmSteerContent), false, `${locale} steer content is still a preview echo`);
    assert.equal(/Instruction preview|引导预览/i.test(dict.confirmSteerInstructionHint), false, `${locale} steer hint is still a preview echo`);
    assert.match(dict.confirmSteerContent, /instruction|引导/);
    assert.match(dict.confirmSteerInstructionHint, /rejected|拒绝/);
    assert.equal(/unavailable/i.test(dict.wbControlStateDONE), false, `${locale} DONE copy repeats unavailable`);
  }
});

test("Goal current-summary copy keys exist in en and zh and stay plain", () => {
  const keys = [
    "goalCurrentSummaryTitle", "goalCurrentObjective", "goalCurrentKeyConstraints",
    "goalCurrentMore", "goalCurrentDetailsSummary", "goalCurrentAllowKey", "goalCurrentDenyKey",
  ].filter((key) => key in EN);
  for (const key of [
    "goalCurrentSummaryTitle", "goalCurrentObjective", "goalCurrentKeyConstraints",
    "goalCurrentMore", "goalCurrentDetailsSummary",
  ]) {
    for (const [locale, dict] of [["en", EN], ["zh", ZH]]) {
      assert.equal(typeof dict[key], "string", `${locale} missing ${key}`);
      assert.ok(dict[key].length > 0, `${locale} empty ${key}`);
    }
  }
  assert.match(EN.goalCurrentDetailsSummary, /\{count\}/);
  assert.match(ZH.goalCurrentDetailsSummary, /\{count\}/);
  assert.ok(keys.length >= 5);
});

test("6C i18n coverage: stale-domain + trimmed/goal keys exist in both locales", () => {
  const keys = [
    "confirmErrorStale", "confirmErrorRefreshHint", "confirmErrorStaleApproval",
    "confirmErrorRefreshHintApproval", "confirmSteerContent", "confirmSteerInstructionHint",
    "confirmTakeoverModeSame", "confirmTakeoverModeCross", "confirmTakeoverConsequence2",
    "wbTakeoverSameNodeShort", "goalCurrentObjective",
    "goalCurrentKeyConstraints", "goalCurrentMore", "goalCurrentDetailsSummary",
    "wbControlsNone", "wbControlStateDONE", "wbHoldUnavailable", "wbSteerUnavailable",
    "wbTakeoverReasonPHASE_NOT_ALLOWED",
  ];
  for (const key of keys) {
    for (const [locale, dict] of [["en", EN], ["zh", ZH]]) {
      const value = dict[key];
      assert.equal(typeof value, "string", `${locale} missing ${key}`);
      assert.ok(value.length > 0, `${locale} empty ${key}`);
    }
  }
});

test("plain-copy scan: 6C default copy has no internal codes", () => {
  const codePattern = /\b(P3|P4|P6|A1|A2|A3|Q2|Q6|Q9|Q10)\b/;
  const keys = [
    "confirmErrorStale", "confirmErrorRefreshHint", "confirmErrorStaleApproval",
    "confirmSteerContent", "confirmSteerInstructionHint", "confirmTakeoverModeSame",
    "confirmTakeoverModeCross", "goalCurrentObjective", "goalCurrentKeyConstraints",
    "goalCurrentMore", "goalCurrentDetailsSummary", "wbControlStateDONE",
    "wbControlStateBLOCKED", "wbControlStateCANCELLED", "wbControlStateQUEUED",
    "wbHoldUnavailable", "wbSteerUnavailable", "wbTakeoverReasonPHASE_NOT_ALLOWED",
  ];
  for (const key of keys) {
    for (const [locale, dict] of [["en", EN], ["zh", ZH]]) {
      assert.equal(codePattern.test(dict[key]), false, `${locale}.${key} leaks code: ${dict[key]}`);
    }
  }
});

if (failures) {
  process.stderr.write(`${failures} Stage 6C behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} Stage 6C behaviour checks passed\n`);
}
