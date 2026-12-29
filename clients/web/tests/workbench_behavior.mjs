/*
 * Stage 3A workbench pure checks: approval business labels/governance/gating,
 * decision & hold request parity, error mapping, preview bounds, Q2 activity,
 * Q6 context audit, handoff, derived insight, and zh/en i18n parity.
 */

import assert from "node:assert/strict";
import { codeCheckRecovery } from "../console/core/workbench/insight.js";
import { STRINGS, createTranslator } from "../console/core/i18n.js";
import {
  ACTIVITY_LIMIT,
  HANDOFF_MAX_APPROVALS,
  HANDOFF_MAX_MANIFEST_DIGESTS,
  HANDOFF_MAX_MISSING_ASSERTIONS,
  HANDOFF_MAX_UNRESOLVED_EFFECTS,
  PREVIEW_MAX_DIFF_CHARS,
  PREVIEW_MAX_DIFF_LINES,
  PREVIEW_MAX_FILES,
  activitySignature,
  approvalChoiceLabelKey,
  approvalDeadlineMs,
  approvalEffectiveState,
  approvalGovernance,
  approvalKindLabelKey,
  approvalQuorum,
  approvalStateLabelKey,
  contextKindLabelKey,
  contextSignature,
  decisionIdempotencyKey,
  decisionRequestBody,
  deriveWorkbenchInsight,
  handoffSignature,
  holdEligibility,
  holdIdempotencyKey,
  holdRequestBody,
  isServerChoice,
  mapDecisionError,
  mapHoldError,
  normalizeActivityPage,
  normalizeApprovalPreview,
  normalizeContextAuditPage,
  normalizeHandoff,
  normalizeHandoffForTask,
  previewSignature,
} from "../console/core/workbench.js";

const tests = [];
let failures = 0;
function test(name, fn) {
  tests.push(name);
  try {
    fn();
  } catch (error) {
    failures += 1;
    process.stderr.write(`not ok - ${name}\n${error && error.stack ? error.stack : error}\n`);
  }
}
const clone = (value) => JSON.parse(JSON.stringify(value));

function task(overrides = {}) {
  return {
    taskId: "task-17",
    rev: "5",
    phase: "WAITING_DECISION",
    creator: "alice@example.com",
    approvalPolicy: { makerChecker: true, requiredApprovals: 2 },
    approvals: [],
    ...overrides,
  };
}
function approval(overrides = {}) {
  return {
    approvalId: "approval-13",
    taskId: "task-17",
    kind: "CORRECTION",
    state: "PENDING",
    approvalRev: "1",
    taskRev: "5",
    boundDigest: "sha256:bound-1",
    executable: true,
    choices: ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
    requiredApprovals: 2,
    decisionCount: 0,
    approvalsRemaining: 2,
    decisions: [],
    remainingSeconds: 120,
    expiresAt: "2026-12-24T10:10:00Z",
    ...overrides,
  };
}
const NOW = Date.parse("2026-12-24T10:08:00Z");

test("approval business labels map kinds/states/choices and fall back to raw", () => {
  assert.equal(approvalKindLabelKey("CORRECTION"), "wbKindCorrection");
  assert.equal(approvalKindLabelKey("FINAL"), "wbKindFinal");
  assert.equal(approvalKindLabelKey("OTHER"), "");
  assert.equal(approvalStateLabelKey("PENDING"), "wbStatePending");
  assert.equal(approvalStateLabelKey("DECIDED"), "wbStateDecided");
  assert.equal(approvalStateLabelKey("EXPIRED"), "wbStateExpired");
  assert.equal(approvalStateLabelKey("REVOKED"), "wbStateRevoked");
  assert.equal(approvalStateLabelKey("SUPERSEDED"), "wbStateSuperseded");
  assert.equal(approvalStateLabelKey("CANCELLED"), "wbStateCancelled");
  assert.equal(approvalChoiceLabelKey("ACCEPT"), "wbChoiceAccept");
  assert.equal(approvalChoiceLabelKey("RETURN"), "wbChoiceReturn");
  assert.equal(approvalChoiceLabelKey("CORRECT"), "wbChoiceCorrect");
  assert.equal(approvalChoiceLabelKey("REPLAN"), "wbChoiceReplan");
  assert.equal(approvalChoiceLabelKey("REQUEST_REVISION"), "wbChoiceRequestRevision");
  assert.equal(approvalChoiceLabelKey("CANCEL"), "wbChoiceCancel");
  const t = createTranslator("en");
  assert.equal(t(approvalKindLabelKey("CORRECTION")), "Correction required");
  assert.equal(t(approvalKindLabelKey("FINAL")), "Acceptance");
  const zh = createTranslator("zh");
  assert.equal(zh(approvalKindLabelKey("CORRECTION")), "要求纠正");
  assert.equal(zh(approvalKindLabelKey("FINAL")), "验收");
});

test("quorum, countdown, effective state and expiry gating", () => {
  const a = approval();
  const q = approvalQuorum(a);
  assert.deepEqual({ required: q.required, count: q.count, remaining: q.remaining }, { required: 2, count: 0, remaining: 2 });
  assert.equal(approvalEffectiveState(a, NOW), "PENDING");
  assert.ok(approvalDeadlineMs(a, NOW) > NOW);
  // Expired by deadline even if the raw state still says PENDING.
  const expired = approval({ state: "PENDING", remainingSeconds: 0, expiresAt: "2026-12-24T10:07:59Z" });
  assert.equal(approvalEffectiveState(expired, NOW), "EXPIRED");
  const govExpired = approvalGovernance(expired, { task: task(), actor: "carol@example.com", now: NOW });
  assert.equal(govExpired.executable, false);
  assert.equal(govExpired.canDecide, false);
  assert.equal(govExpired.denialCode, "EXPIRED");
  // Raw EXPIRED/REVOKED/SUPERSEDED states never become decidable.
  for (const state of ["DECIDED", "EXPIRED", "REVOKED", "SUPERSEDED", "CANCELLED"]) {
    const gov = approvalGovernance(approval({ state }), { task: task(), actor: "carol@example.com", now: NOW });
    assert.equal(gov.canDecide, false, state);
    assert.equal(gov.executable, false, state);
  }
  // Partial quorum counts.
  const partial = approval({
    decisionCount: 1,
    approvalsRemaining: 1,
    decisions: [{ decisionId: "d1", actor: "erin@example.com", choice: "ACCEPT", decidedAt: "2026-12-24T10:00:00Z" }],
  });
  const qp = approvalQuorum(partial);
  assert.deepEqual({ required: qp.required, count: qp.count, remaining: qp.remaining }, { required: 2, count: 1, remaining: 1 });
  assert.equal(qp.decisions[0].actor, "erin@example.com");
});

test("decision gating: executable, maker-checker self, already-decided, choices", () => {
  const t = task();
  const a = approval();
  // Non-creator approver, executable → allowed.
  const carol = approvalGovernance(a, { task: t, actor: "carol@example.com", now: NOW });
  assert.equal(carol.canDecide, true);
  assert.equal(carol.denialCode, "");
  assert.equal(carol.selfApproval, false);
  assert.equal(carol.makerChecker, true);
  // Creator under maker-checker → blocked with self-approval reason.
  const alice = approvalGovernance(a, { task: t, actor: "alice@example.com", now: NOW });
  assert.equal(alice.selfApproval, true);
  assert.equal(alice.canDecide, false);
  assert.equal(alice.denialCode, "SELF_APPROVAL_FORBIDDEN");
  // Actor already recorded a decision on a PENDING quorum approval.
  const already = approval({
    decisions: [{ decisionId: "d1", actor: "carol@example.com", choice: "ACCEPT", decidedAt: "2026-12-24T10:00:00Z" }],
    decisionCount: 1,
    approvalsRemaining: 1,
  });
  const govAlready = approvalGovernance(already, { task: t, actor: "carol@example.com", now: NOW });
  assert.equal(govAlready.actorAlreadyDecided, true);
  assert.equal(govAlready.canDecide, false);
  assert.equal(govAlready.denialCode, "APPROVAL_ALREADY_DECIDED");
  // A different approver can still decide the remaining quorum.
  const erin = approvalGovernance(already, { task: t, actor: "erin@example.com", now: NOW });
  assert.equal(erin.canDecide, true);
  // Not executable.
  const notExec = approvalGovernance(approval({ executable: false }), { task: t, actor: "carol@example.com", now: NOW });
  assert.equal(notExec.canDecide, false);
  assert.equal(notExec.denialCode, "NOT_EXECUTABLE");
  // No server choices → cannot decide.
  const noChoices = approvalGovernance(approval({ choices: [] }), { task: t, actor: "carol@example.com", now: NOW });
  assert.equal(noChoices.canDecide, false);
  assert.deepEqual(noChoices.choices, []);
  // No task context: maker-checker self-gating is fail-open to server authority,
  // but state/executable/choices still gate.
  const noTask = approvalGovernance(a, { task: null, actor: "alice@example.com", now: NOW });
  assert.equal(noTask.selfApproval, false);
  assert.equal(noTask.canDecide, true);
});

test("decision body and idempotency key match legacy parity exactly", () => {
  const a = approval({ approvalRev: "2", taskRev: "5", boundDigest: "sha256:digest-abc" });
  assert.equal(isServerChoice(a, "CORRECT"), true);
  assert.equal(isServerChoice(a, "ACCEPT"), false);
  assert.equal(isServerChoice(a, "correct"), true);
  assert.deepEqual(decisionRequestBody(a, "CORRECT"), {
    choice: "CORRECT",
    expectedTaskRev: "5",
    expectedApprovalRev: "2",
    boundDigest: "sha256:digest-abc",
  });
  assert.equal(decisionRequestBody(a, "ACCEPT"), null);
  assert.equal(
    decisionIdempotencyKey(a, "CORRECT"),
    "ui-decision:approval-13:CORRECT:2:5"
  );
  assert.equal(decisionIdempotencyKey(a, ""), "");
  // Hold parity with legacy holdTask.
  const h = task({ taskId: "task-21", rev: "3" });
  assert.deepEqual(holdRequestBody(h, "operator pause for review"), {
    expectedTaskRev: "3",
    reason: "operator pause for review",
  });
  assert.deepEqual(holdRequestBody(h, ""), {
    expectedTaskRev: "3",
    reason: "manual policy hold",
  });
  assert.equal(holdIdempotencyKey(h), "ui-hold:task-21:3");
  assert.equal(holdRequestBody(null, "x"), null);
  assert.equal(holdIdempotencyKey(null), "");
});

test("decision/hold error mapping covers 403/409/412/404/400/401/network", () => {
  const cases = [
    [{ status: 403, code: "SELF_APPROVAL_FORBIDDEN", message: "creator cannot decide" }, "wbErrorSelfApproval", true],
    [{ status: 403, code: "APPROVER_NOT_AUTHORIZED", message: "no" }, "wbErrorApproverNotAuthorized", true],
    [{ status: 403, code: "FORBIDDEN", message: "no" }, "wbErrorForbidden", true],
    [{ status: 409, code: "APPROVAL_ALREADY_DECIDED", message: "already recorded a decision" }, "wbErrorAlreadyDecided", true],
    [{ status: 409, code: "REV_CONFLICT", message: "changed" }, "wbErrorConflict", true],
    [{ status: 409, code: "APPROVAL_FINAL", message: "HTTP 409 (APPROVAL_FINAL): approval is no longer pending" }, "wbErrorConflict", true],
    [{ status: 412, code: "PRECONDITION_FAILED", message: "stale" }, "wbErrorConflict", true],
    [{ status: 409, code: "BOUND_DIGEST_MISMATCH", message: "digest" }, "wbErrorConflict", true],
    [{ status: 404, code: "NOT_FOUND", message: "missing" }, "wbErrorNotFound", true],
    [{ status: 400, code: "INVALID_REQUEST", message: "bad choice" }, "wbErrorInvalidRequest", false],
    [{ status: 401, code: "UNAUTHENTICATED", message: "no auth" }, "wbErrorUnauthenticated", false],
    [{ message: "Failed to fetch" }, "wbErrorNetwork", false],
    [{ status: 500, code: "INTERNAL", message: "boom" }, "wbErrorGeneric", false],
  ];
  for (const [error, key, refresh] of cases) {
    const mapped = mapDecisionError(error);
    assert.equal(mapped.key, key, JSON.stringify(error));
    assert.equal(mapped.refresh, refresh, key);
    assert.ok(mapped.params.message.length <= 240);
    assert.equal(mapped.params.message.startsWith("HTTP "), false, key);
    if (["wbErrorForbidden", "wbErrorConflict", "wbErrorNotFound"].includes(key)) {
      assert.ok(mapped.params.code, key);
    }
  }
  const holdCases = [
    [{ status: 409, code: "REV_CONFLICT", message: "changed" }, "wbHoldErrorConflict", true],
    [{ status: 409, code: "INVALID_TASK_STATE", message: "not running" }, "wbHoldErrorInvalidState", true],
    [{ status: 403, code: "FORBIDDEN", message: "no" }, "wbHoldErrorForbidden", true],
    [{ status: 404, code: "NOT_FOUND", message: "missing" }, "wbHoldErrorNotFound", true],
    [{ status: 400, code: "INVALID_REQUEST", message: "bad" }, "wbHoldErrorInvalidRequest", false],
    [{ status: 401, code: "UNAUTHENTICATED", message: "no" }, "wbHoldErrorUnauthenticated", false],
    [{ message: "offline" }, "wbHoldErrorGeneric", false],
  ];
  for (const [error, key, refresh] of holdCases) {
    const mapped = mapHoldError(error);
    assert.equal(mapped.key, key, JSON.stringify(error));
    assert.equal(mapped.refresh, refresh, key);
    if (["wbHoldErrorConflict", "wbHoldErrorInvalidState", "wbHoldErrorForbidden", "wbHoldErrorNotFound"].includes(key)) {
      assert.ok(mapped.params.code, key);
    }
  }
});

test("approval preview normalizer: bounded files/diff, warnings objects, malformed", () => {
  assert.equal(normalizeApprovalPreview(undefined).status, "malformed");
  assert.equal(normalizeApprovalPreview({ files: "x" }).status, "malformed");
  const raw = {
    schemaVersion: "1",
    workspaceRev: "W2",
    baselineDigest: "sha256:base",
    generatedAt: "2026-12-24T10:00:00Z",
    previewDigest: "sha256:preview",
    fileCount: 2,
    redactions: 1,
    truncated: true,
    files: [
      {
        path: "web/index.html",
        status: "MODIFIED",
        additions: 3,
        deletions: 1,
        diff: " line1\n+line2\n-line3",
        protected: false,
        outsideAllow: false,
      },
      {
        path: "ac/store.py",
        status: "MODIFIED",
        additions: 0,
        deletions: 1,
        binary: true,
        protected: true,
        outsideAllow: true,
        truncated: true,
        diff: "ignored because binary",
      },
    ],
  };
  const result = normalizeApprovalPreview(raw, { workspaceRev: "W1" });
  assert.equal(result.status, "ok");
  assert.equal(result.preview.files.length, 2);
  assert.equal(result.preview.additions, 3);
  assert.equal(result.preview.deletions, 2);
  assert.equal(result.preview.files[0].diffText, raw.files[0].diff);
  assert.equal(result.preview.files[1].binary, true);
  assert.equal(result.preview.files[1].protected, true);
  assert.equal(result.preview.files[1].outsideAllow, true);
  const warnKeys = result.warnings.map((warning) => warning.key);
  assert.ok(warnKeys.includes("wbPreviewWarnWorkspaceMismatch"));
  assert.ok(warnKeys.includes("wbPreviewWarnRedactions"));
  assert.ok(warnKeys.includes("wbPreviewWarnFlags"));
  assert.ok(warnKeys.includes("wbPreviewWarnTruncated"));
  // File cap, malformed entries, diff line cap, total diff budget.
  const many = {
    schemaVersion: "1",
    workspaceRev: "W1",
    generatedAt: "2026-12-24T10:00:00Z",
    fileCount: 30,
    files: Array.from({ length: 30 }, (_, index) => ({
      path: `f${index}.txt`,
      status: "MODIFIED",
      additions: 1,
      deletions: 0,
      diff: Array.from({ length: 80 }, (_, line) => `+line ${line}`).join("\n"),
    })),
  };
  const capped = normalizeApprovalPreview(many, {});
  assert.equal(capped.preview.files.length, PREVIEW_MAX_FILES);
  assert.equal(capped.preview.filesCapped, true);
  assert.ok(capped.preview.files[0].diffText.split("\n").length <= PREVIEW_MAX_DIFF_LINES);
  assert.ok(capped.preview.files[0].diffText.length <= PREVIEW_MAX_DIFF_CHARS);
  assert.ok(capped.preview.files[0].diffTruncated);
  assert.ok(capped.warnings.some((warning) => warning.key === "wbPreviewWarnFilesCapped"));
  assert.ok(capped.warnings.some((warning) => warning.key === "wbPreviewWarnDiffCapped"));
  // Total budget warning appears with many large diffs.
  const huge = {
    schemaVersion: "1",
    workspaceRev: "W1",
    generatedAt: "2026-12-24T10:00:00Z",
    fileCount: PREVIEW_MAX_FILES,
    files: Array.from({ length: PREVIEW_MAX_FILES }, (_, index) => ({
      path: `h${index}.txt`,
      status: "MODIFIED",
      additions: 1,
      deletions: 0,
      diff: "x".repeat(PREVIEW_MAX_DIFF_CHARS),
    })),
  };
  const hugeNorm = normalizeApprovalPreview(huge, {});
  assert.ok(hugeNorm.warnings.some((warning) => warning.key === "wbPreviewWarnDiffBudget"));
  assert.equal(hugeNorm.preview.diffBudgetSkipped > 0, true);
  assert.ok(previewSignature(result).length > 0);
  assert.equal(previewSignature(result), previewSignature(normalizeApprovalPreview(raw, { workspaceRev: "W1" })));
});

test("activity normalizer: newest first, bounded fields, no raw payload, signatures", () => {
  assert.equal(normalizeActivityPage(null).ok, false);
  const page = {
    items: [
      { eventId: "outbox:1", kind: "TaskCreated", runId: "run-1", goalVersion: "1", seq: "1", payloadRef: "outbox:1", observedAt: "2026-12-24T08:00:00Z", payload: { secret: "RAW" }, rawPayload: "RAW" },
      { eventId: "outbox:2", kind: "ApprovalDecided", runId: "run-1", goalVersion: "1", seq: "2", payloadRef: "outbox:2", observedAt: "2026-12-24T08:01:00Z", epoch: "1" },
      { eventId: "outbox:3", kind: "", runId: "", goalVersion: "", seq: "3", payloadRef: "", observedAt: "2026-12-24T08:02:00Z" },
    ],
    hasMore: true,
    nextCursor: "3",
    gaps: [],
  };
  const norm = normalizeActivityPage(page);
  assert.equal(norm.ok, true);
  assert.equal(norm.data.items.length, 3);
  assert.equal(norm.data.items[0].seq, "3"); // newest first
  assert.equal(norm.data.items[1].kind, "ApprovalDecided");
  assert.equal(norm.data.items[1].epoch, "1");
  assert.equal(norm.data.hasMore, true);
  const serialized = JSON.stringify(norm.data);
  assert.equal(serialized.includes("RAW"), false);
  assert.equal(serialized.includes("payload\""), false);
  assert.ok(activitySignature(norm.data).length > 0);
  assert.notEqual(activitySignature(norm.data), activitySignature({ ...norm.data, hasMore: false }));
  // Server page cap.
  const huge = normalizeActivityPage({ items: Array.from({ length: 150 }, (_, i) => ({ eventId: `e${i}`, kind: "K", seq: String(i) })) });
  assert.equal(huge.data.items.length, ACTIVITY_LIMIT);
});

test("Q6 context normalizer keeps summaries only and never raw manifest contents", () => {
  assert.equal(normalizeContextAuditPage("bad").ok, false);
  const raw = {
    items: [
      {
        manifestId: "manifest-1",
        runId: "run-20",
        commandId: "cmd-23",
        goalVersion: "1",
        p0Digest: "sha256:p0",
        manifestDigest: "sha256:manifest",
        createdAt: "2026-12-24T08:20:00Z",
        manifest: {
          goalVersion: "1",
          planRef: "S1",
          p0Digest: "sha256:p0",
          includedEvidence: [
            { kind: "GOAL", ref: "goal:1", digest: "sha256:g", raw: "RAW-EVIDENCE-TEXT" },
            { kind: "EVIDENCE", ref: "e:1", content: "RAW-CONTENT" },
          ],
          omittedEntries: [{ reason: "budget" }, { reason: "budget" }],
          summarySources: [{ ref: "summary:1" }],
          tokenEstimate: { value: 1200, method: "conservative-char-estimate" },
          renderer: { name: "context-renderer", version: "1.0" },
        },
      },
    ],
    hasMore: true,
    nextCursor: "1",
  };
  const norm = normalizeContextAuditPage(raw);
  assert.equal(norm.ok, true);
  assert.equal(norm.data.items.length, 1);
  const s = norm.data.items[0];
  assert.equal(s.manifestId, "manifest-1");
  assert.equal(s.planRef, "S1");
  assert.equal(s.includedCount, 2);
  assert.deepEqual(s.includedByKind, { GOAL: 1, EVIDENCE: 1 });
  assert.equal(s.omittedCount, 2);
  assert.equal(s.summarySourcesCount, 1);
  assert.equal(s.tokenEstimate, "1200 tokens (conservative-char-estimate)");
  assert.equal(s.tokenEstimateKnown, true);
  assert.equal(s.tokenEstimateValue, "1200");
  assert.equal(s.tokenEstimateMethod, "conservative-char-estimate");
  assert.equal(s.renderer, "context-renderer 1.0");
  assert.equal(contextKindLabelKey("GOAL"), "wbContextKindGoal");
  assert.equal(contextKindLabelKey("CONSTRAINT"), "wbContextKindConstraint");
  assert.equal(contextKindLabelKey("EVIDENCE"), "wbContextKindEvidence");
  assert.equal(contextKindLabelKey("HISTORY"), "wbContextKindHistory");
  assert.equal(contextKindLabelKey("POLICY"), "wbContextKindPolicy");
  assert.equal(contextKindLabelKey("OTHER"), "wbContextKindOther");
  assert.equal(contextKindLabelKey("UNKNOWN-KIND"), "");
  assert.equal(s.p0Digest, "sha256:p0");
  const serialized = JSON.stringify(norm.data);
  for (const rawText of ["RAW-EVIDENCE-TEXT", "RAW-CONTENT", "includedEvidence", "omittedEntries"]) {
    assert.equal(serialized.includes(rawText), false, rawText);
  }
  assert.equal(norm.data.hasMore, true);
  assert.ok(contextSignature(norm.data).length > 0);
  // Empty and malformed entries.
  assert.equal(normalizeContextAuditPage({ items: [], hasMore: false }).data.items.length, 0);
  assert.equal(normalizeContextAuditPage({ items: [null, "bad"], hasMore: false }).data.items.length, 0);
});

test("handoff normalizer: none/malformed/ok, bounds, warnings, run mismatch", () => {
  assert.equal(normalizeHandoff(undefined).status, "none");
  assert.equal(normalizeHandoff(null).status, "none");
  assert.equal(normalizeHandoff("bad").status, "malformed");
  const raw = {
    handoffId: "handoff-1",
    fromRunId: "run-20",
    fromEpoch: "1",
    fromGoalVersion: "1",
    toRunId: "run-21",
    toEpoch: "1",
    toGoalVersion: "1",
    priorWorkspaceRev: "W1",
    priorBundleId: "bundle-1",
    priorBundleRef: "bundle:1",
    priorArtifactRef: "artifact:1",
    priorBundleEligible: true,
    priorBundleDigest: "sha256:prior",
    assertions: { total: 3, PASS: 2, FAIL: 1, UNKNOWN: 0, missing: 1, missingAssertionIds: ["AC04"] },
    priorApprovals: [{ approvalId: "approval-1", kind: "FINAL", state: "DECIDED", choice: "ACCEPT", decisionRef: "d1", approvalRev: "2", createdAt: "2026-12-24T08:00:00Z", updatedAt: "2026-12-24T08:01:00Z" }],
    priorApprovalCount: 1,
    priorManifests: { count: 1, digests: ["sha256:manifest-1"], truncated: false },
    instructionRefs: { prior: "old instruction", new: "new instruction" },
    unresolvedEffects: ["effect-one"],
    handoffDigest: "sha256:handoff",
    createdAt: "2026-12-24T08:10:00Z",
    truncated: false,
    rawBundle: "RAW-BUNDLE-BYTES",
  };
  const norm = normalizeHandoff(raw);
  assert.equal(norm.status, "ok");
  assert.equal(norm.preview.fromRunId, "run-20");
  assert.equal(norm.preview.toRunId, "run-21");
  assert.equal(norm.preview.priorBundleEligible, true);
  assert.equal(norm.preview.priorBundleEligibleKnown, true);
  assert.equal(norm.preview.truncatedKnown, true);
  assert.equal(norm.preview.assertions.pass, 2);
  assert.equal(norm.preview.priorApprovals[0].approvalId, "approval-1");
  assert.equal(norm.preview.manifestDigests[0], "sha256:manifest-1");
  assert.equal(norm.preview.instructionRefs.new, "new instruction");
  assert.equal(norm.preview.unresolvedEffects[0], "effect-one");
  assert.equal(JSON.stringify(norm.preview).includes("RAW-BUNDLE-BYTES"), false);
  assert.ok(handoffSignature(norm).length > 0);
  // Bounded lists.
  const bounded = normalizeHandoff({
    fromRunId: "a",
    toRunId: "b",
    priorApprovals: Array.from({ length: 25 }, (_, i) => ({ approvalId: `a${i}`, kind: "FINAL", state: "DECIDED", choice: "ACCEPT", approvalRev: "1" })),
    priorApprovalCount: 25,
    priorManifests: { count: 40, digests: Array.from({ length: 40 }, (_, i) => `sha256:d${i}`) },
    assertions: { missingAssertionIds: Array.from({ length: 25 }, (_, i) => `m${i}`), missing: 25 },
    unresolvedEffects: Array.from({ length: 40 }, (_, i) => `e${i}`),
    truncated: true,
  });
  assert.equal(bounded.preview.priorApprovals.length, HANDOFF_MAX_APPROVALS);
  assert.equal(bounded.preview.manifestDigests.length, HANDOFF_MAX_MANIFEST_DIGESTS);
  assert.equal(bounded.preview.assertions.missingAssertionIds.length, HANDOFF_MAX_MISSING_ASSERTIONS);
  assert.equal(bounded.preview.unresolvedEffects.length, HANDOFF_MAX_UNRESOLVED_EFFECTS);
  assert.equal(bounded.preview.truncated, true);
  assert.ok(bounded.warnings.length >= 5);
  // Run mismatch warning from task context.
  const mismatched = normalizeHandoffForTask(raw, { currentRunId: "run-22" });
  assert.ok(mismatched.warnings.some((w) => w.key === "wbHandoffWarnRunMismatch"));
  assert.equal(normalizeHandoffForTask(null, { currentRunId: "run-1" }).status, "none");
});

test("derived overview insight uses only server facts and prioritises correctly", () => {
  const baseSop = {
    sopState: "ACTIVE",
    currentStage: { stageId: "S50", title: "Correction", state: "WAITING" },
    blockedReason: null,
    allowedActions: [{ id: "open-A1", actor: "USER", available: true }],
  };
  const baseTask = task({
    approvals: [approval()],
    phase: "WAITING_DECISION",
    approvalPolicy: { makerChecker: true, requiredApprovals: 2 },
  });
  // Non-creator approver can decide → waiting on you, review-decide next.
  const you = deriveWorkbenchInsight({ task: baseTask, sop: baseSop, actor: "carol@example.com", now: NOW });
  assert.equal(you.derived, true);
  assert.equal(you.whereNow.kind, "sop-stage");
  assert.equal(you.whereNow.stageId, "S50");
  assert.equal(you.waitingFor.kind, "you");
  assert.equal(you.nextStep.kind, "review-decide");
  assert.equal(you.canDecideAny, true);
  // Creator under maker-checker → self-blocked; waiting for another approver.
  const self = deriveWorkbenchInsight({ task: baseTask, sop: baseSop, actor: "alice@example.com", now: NOW });
  assert.equal(self.waitingFor.kind, "other-approver-self");
  assert.equal(self.nextStep.kind, "wait-for-approvers");
  // Already-decided actor.
  const alreadyTask = task({
    approvals: [approval({ decisions: [{ actor: "carol@example.com", choice: "ACCEPT", decidedAt: "2026-12-24T10:00:00Z" }], decisionCount: 1, approvalsRemaining: 1 })],
  });
  const already = deriveWorkbenchInsight({ task: alreadyTask, sop: baseSop, actor: "carol@example.com", now: NOW });
  assert.equal(already.waitingFor.kind, "other-approvers-after-you");
  assert.equal(already.nextStep.kind, "wait-for-approvers");
  // Blocked reason (e.g. FINAL expired) wins over approval state; next = resolve.
  const expiredTask = task({ approvals: [approval({ state: "EXPIRED", executable: false })] });
  const blocked = deriveWorkbenchInsight({
    task: expiredTask,
    sop: { ...baseSop, sopState: "ACTIVE", currentStage: { stageId: "S70", title: "Final", state: "UNVERIFIED" }, blockedReason: { code: "APPROVAL_EXPIRED", message: "expired" } },
    actor: "carol@example.com",
    now: NOW,
  });
  assert.equal(blocked.waitingFor.kind, "blocked");
  assert.equal(blocked.waitingFor.code, "APPROVAL_EXPIRED");
  assert.equal(blocked.nextStep.kind, "resolve-blocked");
  // No approvals, SOP allowedActions → allowed-actions advisory.
  const runTask = task({ phase: "RUNNING", approvals: [] });
  const run = deriveWorkbenchInsight({ task: runTask, sop: baseSop, actor: "carol@example.com", now: NOW });
  assert.equal(run.waitingFor.kind, "node-run");
  assert.equal(run.nextStep.kind, "allowed-actions");
  assert.deepEqual(run.nextStep.actions, ["open-A1"]);
  // Ineligible evidence without actions → evidence-ineligible.
  const ineligible = deriveWorkbenchInsight({
    task: task({ phase: "AWAITING_ACCEPTANCE", approvals: [] }),
    sop: { ...baseSop, sopState: "DONE", currentStage: null, allowedActions: [] },
    evidence: { bundles: [{ bundleId: "b1", acceptanceEligible: true, acceptanceEligibleKnown: true }] },
    actor: "carol@example.com",
    now: NOW,
  });
  assert.equal(ineligible.evidenceEligible, "eligible");
  const badEvidence = deriveWorkbenchInsight({
    task: task({ phase: "AWAITING_ACCEPTANCE", approvals: [] }),
    sop: { ...baseSop, sopState: "DONE", currentStage: null, allowedActions: [] },
    evidence: { bundles: [{ bundleId: "b1", acceptanceEligible: false, acceptanceEligibleKnown: true }] },
    actor: "carol@example.com",
    now: NOW,
  });
  assert.equal(badEvidence.nextStep.kind, "evidence-ineligible");
  // DONE terminal, no SOP → where falls back to phase honestly.
  const done = deriveWorkbenchInsight({ task: task({ phase: "DONE", approvals: [] }), sop: null, actor: "carol@example.com", now: NOW });
  assert.equal(done.whereNow.kind, "phase");
  assert.equal(done.waitingFor.kind, "terminal");
  assert.equal(done.nextStep.kind, "done");
  // HOLDING.
  const holding = deriveWorkbenchInsight({ task: task({ phase: "HOLDING", approvals: [] }), sop: null, actor: "carol@example.com", now: NOW });
  assert.equal(holding.waitingFor.kind, "holding");
  assert.equal(holding.nextStep.kind, "holding");
  // CONFLICT/blocked lease.
  const conflict = deriveWorkbenchInsight({
    task: task({ phase: "AWAITING_ACCEPTANCE", approvals: [] }),
    sop: { sopState: "CONFLICT", currentStage: null, blockedReason: { code: "SOP_CONFLICT", message: "ambiguous" }, allowedActions: [] },
    actor: "carol@example.com",
    now: NOW,
  });
  assert.equal(conflict.whereNow.kind, "phase");
  assert.equal(conflict.waitingFor.kind, "blocked");
  assert.equal(conflict.nextStep.kind, "resolve-blocked");
});

test("hold eligibility is gated to RUNNING only (P5 server transition)", () => {
  for (const phase of ["RUNNING"]) {
    const info = holdEligibility({ taskId: "task-21", phase });
    assert.equal(info.available, true, phase);
    assert.equal(info.phase, phase);
    assert.equal(info.code, "");
  }
  for (const phase of ["QUEUED", "PREPARING", "HOLDING", "AWAITING_ACCEPTANCE", "WAITING_DECISION", "CORRECTING", "VERIFYING", "STOPPING", "DONE", "CANCELLED", "BLOCKED", "", null]) {
    const info = holdEligibility({ taskId: "task-1", phase });
    assert.equal(info.available, false, String(phase));
    assert.equal(info.code, "HOLD_REQUIRES_RUNNING");
    assert.ok(["UNKNOWN", ...["QUEUED","PREPARING","HOLDING","AWAITING_ACCEPTANCE","WAITING_DECISION","CORRECTING","VERIFYING","STOPPING","DONE","CANCELLED","BLOCKED"]].includes(info.phase));
  }
  assert.equal(holdEligibility(null).available, false);
  assert.equal(holdEligibility(null).phase, "UNKNOWN");
});

test("handoff missing numeric/boolean fields stay null (render —), never fabricated 0", () => {
  const missing = normalizeHandoff({ fromRunId: "run-a", toRunId: "run-b" });
  assert.equal(missing.status, "ok");
  const p = missing.preview;
  assert.equal(p.priorApprovalCount, null);
  assert.equal(p.manifestCount, null);
  assert.equal(p.assertions.total, null);
  assert.equal(p.assertions.pass, null);
  assert.equal(p.assertions.fail, null);
  assert.equal(p.assertions.unknown, null);
  assert.equal(p.assertions.missing, null);
  assert.equal(p.priorBundleEligible, null);
  assert.equal(p.priorBundleEligibleKnown, false);
  assert.equal(p.truncatedKnown, false);
  assert.equal(p.unresolvedEffectsKnown, false);
  assert.deepEqual(p.unresolvedEffects, []);
  assert.ok(missing.warnings.some((w) => w.key === "wbHandoffWarnMissingFields"));
  const keys = missing.warnings.map((w) => w.key);
  assert.ok(keys.includes("wbHandoffWarnMissingFields"));
  // Present but malformed numeric fields are also missing, not coerced to 0.
  const malformed = normalizeHandoff({
    fromRunId: "run-a",
    toRunId: "run-b",
    priorApprovalCount: "not-a-number",
    priorManifests: { count: -3, digests: [] },
    assertions: { total: "x", PASS: 1, FAIL: 0, UNKNOWN: 0, missing: 0 },
    priorBundleEligible: "yes",
    truncated: false,
    unresolvedEffects: [],
  });
  assert.equal(malformed.preview.priorApprovalCount, null);
  assert.equal(malformed.preview.manifestCount, null);
  assert.equal(malformed.preview.assertions.total, null);
  assert.equal(malformed.preview.assertions.pass, 1);
  assert.equal(malformed.preview.priorBundleEligible, null);
  assert.ok(malformed.warnings.some((w) => w.key === "wbHandoffWarnMissingFields"));
  // Zero is a real reported value and stays 0 (not missing).
  const zeros = normalizeHandoff({
    fromRunId: "run-a",
    toRunId: "run-b",
    priorApprovalCount: 0,
    priorApprovals: [],
    priorManifests: { count: 0, digests: [], truncated: false },
    assertions: { total: 0, PASS: 0, FAIL: 0, UNKNOWN: 0, missing: 0, missingAssertionIds: [] },
    priorBundleEligible: false,
    truncated: false,
    unresolvedEffects: [],
  });
  assert.equal(zeros.preview.priorApprovalCount, 0);
  assert.equal(zeros.preview.manifestCount, 0);
  assert.equal(zeros.preview.assertions.total, 0);
  assert.equal(zeros.preview.priorBundleEligible, false);
  assert.equal(zeros.preview.truncatedKnown, true);
  assert.equal(zeros.warnings.some((w) => w.key === "wbHandoffWarnMissingFields"), false);
});

test("Q6/handoff/zh review-fix i18n keys and localized formatting templates exist", () => {
  const en = STRINGS.en;
  const zh = STRINGS.zh;
  for (const key of [
    "wbHoldUnavailable",
    "wbBoolTrue",
    "wbBoolFalse",
    "wbApprovalMakerCheckerNoteBlocked",
    "wbApprovalSelfWarningMerged",
    "wbContextHead",
    "wbContextIncludedBadge",
    "wbContextOmittedBadge",
    "wbContextEvidenceSummary",
    "wbContextTokenEstimate",
    "wbContextTokenNotReported",
    "wbContextKindGoal",
    "wbContextKindEvidence",
    "wbHandoffApprovalMeta",
    "wbHandoffAssertionsSummary",
    "wbHandoffEffectsUnknown",
    "wbHandoffManifestsUnknown",
  ]) {
    assert.equal(typeof en[key], "string", `en ${key}`);
    assert.equal(typeof zh[key], "string", `zh ${key}`);
  }
  // Stage 6C: phase codes are humanized in unavailable one-liners.
  assert.match(en.wbHoldUnavailable, /running/i);
  assert.match(zh.wbHoldUnavailable, /运行中/);
  assert.doesNotMatch(en.wbHoldUnavailable, /RUNNING|HOLDING/);
  assert.doesNotMatch(zh.wbHoldUnavailable, /RUNNING|HOLDING/);
  assert.equal(en.wbBoolTrue, "Yes");
  assert.equal(zh.wbBoolTrue, "是");
  assert.equal(en.wbBoolFalse, "No");
  assert.equal(zh.wbBoolFalse, "否");
  assert.match(zh.wbContextHead, /目标 v/);
  assert.match(zh.wbContextEvidenceSummary, /已纳入/);
  assert.match(zh.wbContextEvidenceSummary, /已省略/);
  assert.match(zh.wbContextEvidenceSummary, /摘要来源/);
  assert.match(zh.wbContextTokenEstimate, /词元/);
  assert.match(zh.wbContextTokenNotReported, /未报告/);
  const zt = createTranslator("zh");
  const evidence = zt("wbContextEvidenceSummary", {
    included: 2,
    omitted: 11,
    sources: 1,
    breakdown: zt("wbContextEvidenceBreakdown", { breakdown: "目标 1、证据 1" }),
  });
  assert.match(evidence, /已纳入 2（目标 1、证据 1） · 已省略 11 · 摘要来源 1/);
  assert.doesNotMatch(evidence, /included|omitted|summary sources|goal/i);
  const tokens = zt("wbContextTokenEstimate", { value: "1200", method: zt("wbContextTokenMethod", { method: "conservative-char-estimate" }) });
  assert.match(tokens, /约 1200 词元（conservative-char-estimate）/);
  assert.doesNotMatch(tokens, /not reported/i);
  assert.equal(zt("wbContextTokenNotReported"), "未报告");
  const approvalMeta = zt("wbHandoffApprovalMeta", { decisionRef: "bundle-14", approvalRev: "2", created: "2026-12-24 08:30 UTC", updated: "2026-12-24 08:30 UTC" });
  assert.match(approvalMeta, /决定引用 bundle-14/);
  assert.match(approvalMeta, /审批版本 2/);
  assert.match(approvalMeta, /创建 2026-12-24 08:30 UTC/);
  assert.match(approvalMeta, /更新 2026-12-24 08:30 UTC/);
  assert.doesNotMatch(approvalMeta, /decisionRef|approvalRev|created|updated/);
  const assertions = zt("wbHandoffAssertionsSummary", { total: 1, pass: 1, fail: 0, unknown: 0, missing: 0 });
  assert.equal(assertions, "总计 1 · 通过 1 · 失败 0 · 未知 0 · 缺失 0");
  assert.doesNotMatch(assertions, /PASS|FAIL|UNKNOWN|missing/);
  assert.match(en.wbApprovalMakerCheckerNoteEnabled, /decisions are enabled/);
  assert.doesNotMatch(zh.wbApprovalMakerCheckerNoteBlocked, /可以决定/);
  assert.match(zh.workspaceLegacyNote, /原生任务工作台/);
  assert.match(zh.workspaceLegacyNote, /旧版操作卡片/);
  assert.match(zh.workspaceLegacyNote, /\?legacy=1/);
  assert.match(en.workspaceLegacyNote, /native task workbench/);
  assert.match(en.workspaceLegacyNote, /Legacy operation cards/);
  assert.match(en.workspaceLegacyNote, /\?legacy=1/);
  assert.doesNotMatch(en.workspaceLegacyNote, /remain below until Stage 3\b/);
  assert.doesNotMatch(en.workspaceLegacyNote, /remain legacy controls until Stage 3B/i);
  assert.doesNotMatch(zh.workspaceLegacyNote, /保留在下方/);
  assert.doesNotMatch(zh.workspaceLegacyNote, /直至阶段 3B/);
});

test("workbench zh/en i18n keys exist and distinguish key labels", () => {
  const wbKeys = Object.keys(STRINGS.en).filter((key) => key.startsWith("wb"));
  assert.ok(wbKeys.length >= 200, String(wbKeys.length));
  for (const key of wbKeys) {
    assert.equal(typeof STRINGS.zh[key], "string", `zh missing ${key}`);
    assert.ok(STRINGS.zh[key].length > 0, `zh empty ${key}`);
  }
  assert.equal(STRINGS.en.wbKindCorrection, "Correction required");
  assert.equal(STRINGS.zh.wbKindCorrection, "要求纠正");
  assert.equal(STRINGS.en.wbKindFinal, "Acceptance");
  assert.equal(STRINGS.zh.wbKindFinal, "验收");
  assert.match(STRINGS.en.wbPreviewNote, /Advisory only/i);
  assert.match(STRINGS.zh.wbPreviewNote, /仅供参考/);
  assert.match(STRINGS.en.wbActivityNote, /Latest outbox events first/i);
  assert.match(STRINGS.zh.wbActivityNote, /outbox 事件/);
  assert.match(STRINGS.en.wbContextNote, /full render preview and context control are not available/i);
  assert.match(STRINGS.zh.wbContextNote, /不提供完整渲染预览与上下文控制/);
  assert.match(STRINGS.en.wbHandoffNote, /Advisory prior-run context only/i);
  assert.match(STRINGS.zh.wbHandoffNote, /先前运行的建议上下文/);
  assert.match(STRINGS.en.wbLegacyControlsLabel, /fallback/i);
  assert.match(STRINGS.zh.wbLegacyControlsLabel, /回退/);
  assert.doesNotMatch(STRINGS.en.wbLegacyControlsLabel, /Stage 3B migration/i);
  assert.doesNotMatch(STRINGS.zh.wbLegacyControlsLabel, /Stage 3B 迁移/);
  // Stage 8: human notices no longer expose optimistic/rev/raw PENDING jargon.
  for (const key of ["wbDecisionAccepted", "wbDecisionPartial", "wbDecisionSubmitting"]) {
    assert.equal(STRINGS.en[key].includes("optimistic"), false, key);
    assert.doesNotMatch(STRINGS.en[key], /rev|PENDING/, key);
  }
  assert.match(STRINGS.en.wbDecisionAccepted, /Decision recorded/i);
  assert.match(STRINGS.en.wbDecisionSubmitting, /waiting for the server/i);
});

test("review-only code changes require a current personal run and independent evidence", () => {
  const file = { path: "lib/a.rb", status: "MODIFIED", additions: 1, deletions: 1, diff: "+safe" };
  const prior = { runId: "r1", kind: "CORRECTION", state: "DECIDED", choice: "CORRECT",
    boundFacts: { preview: { schemaVersion: "1", fileCount: 1, workspaceRev: "W1", previewDigest: "d", files: [file] } } };
  const current = { currentRunId: "r1", phase: "VERIFYING", goalVersion: "1", approvals: [prior],
    approvalPolicy: { makerChecker: false, requiredApprovals: 1 } };
  const report = { runId: "r1", goalVersion: "1", workspaceRev: "W1",
    acceptanceEligible: false, acceptanceEligibleKnown: true, missingAssertions: [], unresolvedEffects: [],
    assertions: ["CODEUNIT", "CODEUNIT-PROTECTED", "CODEUNIT-TESTS"].map((assertionId, index) => ({
      assertionId, source: "INDEPENDENT_VERIFIER", status: index === 2 ? "UNKNOWN" : "PASS",
    })),
  };
  assert.equal(codeCheckRecovery(current, report).preview.files[0].diffText, "+safe");
  for (const override of [{ currentRunId: "r2" }, { goalVersion: "2" }, { acceptanceMode: "ACCEPTANCE_V1" },
    { phase: "DONE" }, { approvalPolicy: { makerChecker: true, requiredApprovals: 1 } },
    { approvalPolicy: { makerChecker: false, requiredApprovals: 2 } }]) {
    assert.equal(codeCheckRecovery({ ...current, ...override }, report), null);
  }
  for (const override of [{ missingAssertions: ["missing"] }, { unresolvedEffects: ["unresolved"] },
    { assertions: report.assertions.slice(1) }, { acceptanceEligible: true }]) {
    assert.equal(codeCheckRecovery(current, { ...report, ...override }), null);
  }
  assert.equal(codeCheckRecovery(current, { ...report, workspaceRev: "W2" }).preview, null);
  file.protected = true;
  assert.equal(codeCheckRecovery(current, report).preview, null);
  report.assertions[2].status = "FAIL";
  assert.deepEqual(codeCheckRecovery(current, report), { failed: true, preview: null });
  report.assertions[0].source = "CLIENT_SELF_REPORT";
  assert.equal(codeCheckRecovery(current, report), null);
});

let asyncFailed = 0;
if (failures || asyncFailed) {
  process.stderr.write(`${failures + asyncFailed} workbench behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length} workbench behaviour checks passed\n`);
}
