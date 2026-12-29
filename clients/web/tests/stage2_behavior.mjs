/*
 * Stage 2 pure-module checks: Q9 SOP projection + Q10 evidence-bundle
 * normalizers, truthful state mapping (UNVERIFIED never PASS), evidence bounds,
 * legacy/unsupported degrade handling, TaskSummary title priority/detail-cache
 * skip and zh/en i18n parity. No DOM/browser dependencies.
 */

import assert from "node:assert/strict";
import { STRINGS, createTranslator } from "../console/core/i18n.js";
import { deriveTaskTitle } from "../console/core/format.js";
import { createDetailCache } from "../console/core/tasks.js";
import {
  ASSERTION_STATUSES,
  GATE_STATUSES,
  SOP_STATES,
  STAGE_STATES,
  assertionStatusLabelKey,
  assertionTone,
  boundedEvidenceText,
  evidenceContentSignature,
  evidenceEligibilityLabelKey,
  evidenceEligibilityState,
  evidenceEligibilityTone,
  evidenceEligibleAttr,
  evidenceItemText,
  evidenceRefStatusLabelKey,
  evidenceRefTone,
  exitEvidenceStatusLabelKey,
  exitEvidenceTone,
  gateStatusLabelKey,
  gateStatusTone,
  groupAssertions,
  hasCjkText,
  isDegradedSopState,
  latestEvidenceBundle,
  normalizeEvidenceBundles,
  normalizeSopProjection,
  shortDigest,
  sopContentSignature,
  sopHasContractCjkTitles,
  sopDegradedCopyKey,
  sopStateLabelKey,
  sopStateTone,
  stageStateLabelKey,
  stageStateTone,
} from "../console/core/sop.js";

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

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function sampleSop() {
  return {
    schemaVersion: "1",
    taskId: "task-7",
    taskRev: "4",
    evaluatedAt: "2026-12-24T10:00:00Z",
    factsCursor: "facts-9",
    profile: "stage2-readonly-profile-a",
    sopState: "ACTIVE",
    degraded: null,
    sop: {
      sopId: "timeline-change",
      version: "1",
      sopRef: "timeline-change@1",
      name: "Timeline change",
      workflowDigest: "sha256:abc123",
    },
    plan: {
      planId: "plan-1",
      planRef: "S1",
      planVersion: 1,
      goalVersion: 2,
      sopRef: "timeline-change@1",
      planDigest: "sha256:def456",
      pinnedAt: "2026-12-24T09:00:00Z",
    },
    run: { runId: "run-1", epoch: 1, state: "ACTIVE", planRef: "S1", historical: false },
    currentStage: { stageId: "S40", title: "Implement", state: "ACTIVE", attempt: 1 },
    stages: [
      {
        stageId: "S00",
        title: "Goal & plan",
        state: "PASSED",
        exitEvidence: [
          { label: "G1 goal", status: "PASS", ref: { kind: "GOAL_VERSION", id: "g2" } },
          { label: "K1 capability", status: "UNVERIFIED", ref: { kind: "PLAN", id: "plan-1" } },
        ],
      },
      { stageId: "S10", title: "Run claimed", state: "PASSED", exitEvidence: [] },
      { stageId: "S20", title: "Install", state: "NOT_OBSERVABLE", exitEvidence: [] },
      { stageId: "S30", title: "Plan pinned", state: "PASSED", exitEvidence: [] },
      {
        stageId: "S40",
        title: "Implement",
        state: "ACTIVE",
        attempt: 1,
        exitEvidence: [{ label: "command receipt", status: "WAITING", ref: null }],
      },
      { stageId: "S50", title: "Correction approval", state: "WAITING", exitEvidence: [] },
      { stageId: "S60", title: "Evidence", state: "UNVERIFIED", exitEvidence: [] },
      { stageId: "S70", title: "Final approval", state: "WAITING", exitEvidence: [] },
      { stageId: "S80", title: "Task done", state: "NOT_STARTED", exitEvidence: [] },
    ],
    gates: [
      {
        gateId: "E-S00-S10",
        from: "S00",
        to: "S10",
        kind: "DETERMINISTIC",
        status: "PASS",
        refs: [{ kind: "PLAN", id: "plan-1" }],
        reasonCode: "",
      },
      {
        gateId: "E-S60-S40",
        from: "S60",
        to: "S40",
        kind: "EVIDENCE",
        status: "UNKNOWN",
        refs: [],
        reasonCode: "E-S60-S40_NOT_OBSERVABLE",
      },
      {
        gateId: "E-S70-S80",
        from: "S70",
        to: "S80",
        kind: "APPROVAL",
        status: "WAITING",
        refs: [{ kind: "APPROVAL", id: "approval-9" }],
        reasonCode: "",
      },
    ],
    allowedActions: [
      { id: "start-run", actor: "USER", available: true },
      { id: "record-evidence", actor: "USER", available: false },
    ],
    evidenceRefs: [
      { kind: "RUN", id: "run-1", status: "PASS" },
      { kind: "EVIDENCE_BUNDLE", id: "bundle-1", status: "WAITING" },
    ],
    blockedReason: null,
    // Fields outside the pinned contract must never survive normalization.
    instructions: "SECRET INSTRUCTIONS",
    boundFacts: { raw: true },
    preview: "raw preview",
    manifest: { artifacts: ["bytes"] },
    artifactBytes: "QUJD",
  };
}

function sampleEvidence() {
  return {
    schemaVersion: "1",
    taskId: "task-7",
    taskRev: "4",
    runId: "run-1",
    bundles: [
      {
        bundleId: "bundle-2",
        runId: "run-1",
        goalVersion: 2,
        planRef: "S1",
        workspaceRev: "wr-9",
        bundleRef: "bundle:2",
        artifactRef: "artifact:2",
        acceptanceEligible: true,
        digest: "sha256:0123456789abcdef0123456789abcdef",
        createdAt: "2026-12-24T10:00:00Z",
        assertions: [
          {
            assertionId: "AC01",
            status: "PASS",
            expected: "timeline advances",
            actual: "timeline advanced",
            source: "verify-timeline",
            evidenceRef: "artifact:timeline",
            verifierVersion: "1.2.3",
          },
          {
            assertionId: "AC02",
            status: "FAIL",
            expected: "no regression",
            actual: "regression found",
            source: "verify-regression",
            evidenceRef: "artifact:regression",
            verifierVersion: "1.2.3",
          },
          {
            assertionId: "AC03",
            status: "UNKNOWN",
            expected: "visual check",
            actual: "not observed",
            source: "verify-visual",
            evidenceRef: "artifact:visual",
            verifierVersion: "1.2.3",
          },
        ],
        unresolvedEffects: ["draft artifact remains"],
        missingAssertions: [{ assertionId: "AC09", label: "performance" }],
      },
      {
        bundleId: "bundle-1",
        runId: "run-1",
        goalVersion: 2,
        planRef: "S1",
        acceptanceEligible: false,
        digest: "sha256:older",
        createdAt: "2026-12-24T09:00:00Z",
        assertions: [],
        unresolvedEffects: [],
        missingAssertions: [],
      },
    ],
    truncated: false,
    artifactBytes: "QUJD",
    manifest: { secret: "bytes" },
    preview: "raw preview",
  };
}

test("stage/gate/assertion mappings never map UNVERIFIED or UNKNOWN to PASS", () => {
  assert.equal(stageStateLabelKey("PASSED"), "sopStagePassed");
  assert.equal(stageStateTone("PASSED"), "done");
  for (const state of ["UNVERIFIED", "NOT_OBSERVABLE", "NOT_STARTED", "BLOCKED", "WAITING", "ACTIVE"]) {
    assert.notEqual(stageStateTone(state), "done", state);
    assert.notEqual(stageStateLabelKey(state), "sopStagePassed", state);
  }
  assert.equal(stageStateLabelKey("UNVERIFIED"), "sopStageUnverified");
  assert.equal(stageStateTone("UNVERIFIED"), "warning");
  assert.equal(stageStateTone("NOT_OBSERVABLE"), "idle");
  assert.equal(stageStateTone("NOT_STARTED"), "idle");
  // Unknown/absent stage states stay unknown, never PASS.
  assert.equal(stageStateLabelKey("SOMETHING_NEW"), "sopStageUnknown");
  assert.equal(stageStateTone("SOMETHING_NEW"), "warning");
  assert.equal(stageStateTone(undefined), "warning");
  assert.equal(gateStatusLabelKey("PASS"), "sopGatePass");
  assert.notEqual(gateStatusLabelKey("UNKNOWN"), "sopGatePass");
  assert.notEqual(gateStatusTone("UNKNOWN"), "done");
  assert.equal(gateStatusTone("PASS"), "done");
  assert.equal(gateStatusLabelKey("NOT_APPLICABLE"), "sopGateNotApplicable");
  assert.equal(exitEvidenceStatusLabelKey("UNVERIFIED"), "sopExitUnverified");
  assert.notEqual(exitEvidenceTone("UNVERIFIED"), "done");
  assert.equal(evidenceRefStatusLabelKey("UNVERIFIED"), "sopEvidenceRefUnverified");
  assert.notEqual(evidenceRefTone("UNVERIFIED"), "done");
  assert.equal(assertionStatusLabelKey("UNKNOWN"), "evidenceAssertionUnknown");
  assert.notEqual(assertionTone("UNKNOWN"), "done");
  assert.equal(assertionTone("PASS"), "done");
  // Exhaustive: no stage state other than PASSED gets the done tone.
  for (const state of [...STAGE_STATES, "UNKNOWN"]) {
    if (state !== "PASSED") assert.notEqual(stageStateTone(state), "done", state);
  }
  for (const status of [...GATE_STATUSES, "UNKNOWN"]) {
    if (status !== "PASS") assert.notEqual(gateStatusTone(status), "done", status);
  }
  for (const status of [...ASSERTION_STATUSES, "UNKNOWN"]) {
    if (status !== "PASS") assert.notEqual(assertionTone(status), "done", status);
  }
});

test("SOP state labels, tones, degraded copy and profile semantics", () => {
  assert.deepEqual(SOP_STATES, [
    "ACTIVE",
    "LEGACY_UNAVAILABLE",
    "UNSUPPORTED_SOP_REF",
    "CONFLICT",
    "BLOCKED",
    "DONE",
  ]);
  assert.equal(sopStateLabelKey("ACTIVE"), "sopStateActive");
  assert.equal(sopStateTone("DONE"), "done");
  assert.equal(sopStateTone("BLOCKED"), "blocked");
  assert.equal(sopStateTone("CONFLICT"), "blocked");
  assert.equal(sopStateTone("LEGACY_UNAVAILABLE"), "idle");
  assert.equal(sopStateTone("UNSUPPORTED_SOP_REF"), "idle");
  assert.equal(isDegradedSopState("LEGACY_UNAVAILABLE"), true);
  assert.equal(isDegradedSopState("UNSUPPORTED_SOP_REF"), true);
  assert.equal(isDegradedSopState("ACTIVE"), false);
  assert.equal(sopDegradedCopyKey("LEGACY_UNAVAILABLE"), "sopDegradedLegacy");
  assert.equal(sopDegradedCopyKey("UNSUPPORTED_SOP_REF"), "sopDegradedUnsupported");
  const t = createTranslator("en");
  assert.match(t(sopDegradedCopyKey("LEGACY_UNAVAILABLE")), /SOP progress unavailable \(legacy\)/);
});

test("Q9 normalizer keeps only pinned allowlisted fields and preserves order", () => {
  const result = normalizeSopProjection(sampleSop());
  assert.equal(result.ok, true);
  const data = result.data;
  assert.equal(data.sopState, "ACTIVE");
  assert.equal(data.profile, "stage2-readonly-profile-a");
  assert.equal(data.sop.sopRef, "timeline-change@1");
  assert.equal(data.plan.planRef, "S1");
  assert.equal(data.run.runId, "run-1");
  assert.equal(data.currentStage.stageId, "S40");
  assert.equal(data.stages.length, 9);
  assert.deepEqual(data.stages.map((stage) => stage.stageId), [
    "S00",
    "S10",
    "S20",
    "S30",
    "S40",
    "S50",
    "S60",
    "S70",
    "S80",
  ]);
  assert.equal(data.stages[0].exitEvidence[1].status, "UNVERIFIED");
  assert.equal(data.gates[1].status, "UNKNOWN");
  assert.equal(data.gates[1].reasonCode, "E-S60-S40_NOT_OBSERVABLE");
  assert.equal(data.allowedActions[1].available, false);
  assert.equal(data.evidenceRefs[1].status, "WAITING");
  const serialized = JSON.stringify(data);
  for (const rawField of [
    "SECRET INSTRUCTIONS",
    "boundFacts",
    "raw preview",
    "manifest",
    "artifactBytes",
    "QUJD",
  ]) {
    assert.equal(serialized.includes(rawField), false, rawField);
  }
});

test("Q9 normalizer rejects malformed payloads and maps unknown states to UNKNOWN", () => {
  assert.equal(normalizeSopProjection(null).ok, false);
  assert.equal(normalizeSopProjection("nope").ok, false);
  assert.equal(normalizeSopProjection({ sopState: "BOGUS" }).ok, false);
  const raw = sampleSop();
  raw.stages[4].state = "ACTIVE_ISH";
  raw.gates[0].status = "MAYBE";
  raw.evidenceRefs[0].status = "GREEN";
  raw.allowedActions[0].available = "true";
  const result = normalizeSopProjection(raw);
  assert.equal(result.ok, true);
  assert.equal(result.data.stages[4].state, "UNKNOWN");
  assert.equal(result.data.gates[0].status, "UNKNOWN");
  assert.equal(result.data.evidenceRefs[0].status, "UNKNOWN");
  assert.equal(result.data.allowedActions[0].available, false);
  assert.notEqual(stageStateTone(result.data.stages[4].state), "done");
});

test("Q9 normalizer bounds stages/gates/actions/refs and drops invalid entries", () => {
  const raw = sampleSop();
  raw.stages = Array.from({ length: 80 }, (_, index) => ({
    stageId: `X${index}`,
    title: "x".repeat(400),
    state: "PASSED",
    exitEvidence: Array.from({ length: 20 }, () => ({
      label: "l".repeat(200),
      status: "PASS",
      ref: null,
    })),
  }));
  raw.gates = Array.from({ length: 80 }, (_, index) => ({
    gateId: `E-${index}`,
    from: "S00",
    to: "S10",
    kind: "X".repeat(200),
    status: "PASS",
    refs: Array.from({ length: 20 }, () => ({ kind: "K", id: "i".repeat(300) })),
    reasonCode: "R".repeat(300),
  }));
  raw.evidenceRefs = Array.from({ length: 80 }, () => ({
    kind: "RUN",
    id: "r".repeat(500),
    status: "PASS",
  }));
  raw.allowedActions = Array.from({ length: 80 }, (_, index) => ({
    id: `a${index}`,
    actor: "USER",
    available: true,
  }));
  raw.startup = { extra: true };
  const result = normalizeSopProjection(raw);
  assert.equal(result.ok, true);
  assert.equal(result.truncated, true);
  assert.equal(result.data.stages.length, 64);
  assert.equal(result.data.stages[0].exitEvidence.length, 16);
  assert.equal(result.data.stages[0].exitEvidenceTruncated, true);
  assert.ok(result.data.stages[0].title.length <= 200);
  assert.equal(result.data.gates.length, 64);
  assert.ok(result.data.gates[0].refs.length <= 8);
  assert.ok(result.data.gates[0].kind.length <= 48);
  assert.equal(result.data.evidenceRefs.length, 64);
  assert.ok(result.data.evidenceRefs[0].id.length <= 160);
  assert.equal(result.data.allowedActions.length, 32);
  assert.equal("startup" in result.data, false);
});

test("Q9 legacy/unsupported/CONFLICT/BLOCKED states are truthful and non-fabricating", () => {
  for (const state of ["LEGACY_UNAVAILABLE", "UNSUPPORTED_SOP_REF"]) {
    const raw = sampleSop();
    raw.sopState = state;
    raw.degraded = { code: state, message: "No plan pinned for this task." };
    raw.sop = null;
    raw.plan = null;
    raw.currentStage = null;
    raw.stages = [];
    raw.gates = [];
    raw.allowedActions = [];
    raw.evidenceRefs = [];
    raw.blockedReason = null;
    const result = normalizeSopProjection(raw);
    assert.equal(result.ok, true, state);
    assert.equal(result.data.sopState, state);
    assert.equal(result.data.degraded.code, state);
    assert.equal(result.data.stages.length, 0);
    assert.equal(result.data.gates.length, 0);
    assert.equal(result.data.currentStage, null);
    assert.equal(result.data.blockedReason, null);
    assert.equal(isDegradedSopState(result.data.sopState), true);
  }
  const conflict = sampleSop();
  conflict.sopState = "CONFLICT";
  conflict.currentStage = null;
  conflict.blockedReason = { code: "SOP_CONFLICT", message: "Ambiguous latest bundle." };
  conflict.stages = [];
  conflict.gates = [];
  const blocked = normalizeSopProjection(conflict);
  assert.equal(blocked.ok, true);
  assert.equal(blocked.data.sopState, "CONFLICT");
  assert.equal(blocked.data.currentStage, null);
  assert.equal(blocked.data.blockedReason.code, "SOP_CONFLICT");
  assert.notEqual(sopStateTone("CONFLICT"), "done");
  const doneRaw = sampleSop();
  doneRaw.sopState = "DONE";
  doneRaw.currentStage = { stageId: "S80", title: "Task done", state: "PASSED" };
  doneRaw.blockedReason = null;
  const done = normalizeSopProjection(doneRaw);
  assert.equal(done.ok, true);
  assert.equal(done.data.sopState, "DONE");
  assert.equal(sopStateTone("DONE"), "done");
  // S80 audit-record UNVERIFIED stays UNVERIFIED even when S80 stage is PASSED.
  const s80 = sampleSop();
  s80.stages[8] = {
    stageId: "S80",
    title: "Task done",
    state: "PASSED",
    exitEvidence: [{ label: "audit-record", status: "UNVERIFIED", ref: null }],
  };
  const s80Data = normalizeSopProjection(s80).data;
  assert.equal(s80Data.stages[8].state, "PASSED");
  assert.equal(s80Data.stages[8].exitEvidence[0].status, "UNVERIFIED");
  assert.equal(exitEvidenceTone(s80Data.stages[8].exitEvidence[0].status), "warning");
});

test("Q10 normalizer keeps latest bundle allowlist, assertion groups and run context", () => {
  const result = normalizeEvidenceBundles(sampleEvidence());
  assert.equal(result.ok, true);
  const data = result.data;
  assert.equal(data.runId, "run-1");
  assert.equal(data.bundles.length, 2);
  assert.equal(data.truncated, false);
  const latest = latestEvidenceBundle(data);
  assert.equal(latest.bundleId, "bundle-2");
  assert.equal(latest.acceptanceEligible, true);
  assert.equal(latest.workspaceRev, "wr-9");
  assert.equal(latest.goalVersion, "2");
  assert.equal(latest.planRef, "S1");
  assert.equal(latest.assertions.length, 3);
  assert.equal(latest.assertions[2].status, "UNKNOWN");
  assert.equal(latest.unresolvedEffects[0], "draft artifact remains");
  assert.equal(latest.missingAssertions[0], "performance");
  const grouped = groupAssertions(latest);
  assert.deepEqual(grouped.counts, { PASS: 1, FAIL: 1, UNKNOWN: 1, total: 3 });
  assert.equal(grouped.groups.PASS[0].assertionId, "AC01");
  assert.equal(grouped.groups.FAIL[0].assertionId, "AC02");
  assert.equal(grouped.groups.UNKNOWN[0].assertionId, "AC03");
  const serialized = JSON.stringify(data);
  for (const rawField of ["artifactBytes", "manifest", "raw preview", "QUJD"]) {
    assert.equal(serialized.includes(rawField), false, rawField);
  }
  // Older bundle remains selectable only as data; the panel uses the newest.
  assert.equal(data.bundles[1].acceptanceEligible, false);
});

test("Q10 evidence text and lists are bounded; unknown statuses never PASS", () => {
  const raw = sampleEvidence();
  const long = "A".repeat(900) + "\nline2";
  raw.bundles[0].assertions = [
    {
      assertionId: "X".repeat(900),
      status: "PASS_ISH",
      expected: long,
      actual: "B".repeat(700),
      source: "S".repeat(800),
      evidenceRef: "R".repeat(800),
      verifierVersion: "V".repeat(800),
    },
    ...Array.from({ length: 520 }, (_, index) => ({
      assertionId: `A${index}`,
      status: "PASS",
      expected: "ok",
      actual: "ok",
      source: "s",
      evidenceRef: "e",
      verifierVersion: "1",
    })),
  ];
  raw.bundles[0].unresolvedEffects = Array.from({ length: 40 }, () => "U".repeat(800));
  raw.bundles[0].missingAssertions = [{ label: "L".repeat(800) }];
  raw.bundles = Array.from({ length: 25 }, (_, index) => ({
    ...clone(raw.bundles[0]),
    bundleId: `bundle-${index}`,
  }));
  const result = normalizeEvidenceBundles(raw);
  assert.equal(result.ok, true);
  assert.equal(result.data.truncated, true);
  assert.equal(result.data.bundles.length, 20);
  const latest = result.data.bundles[0];
  assert.equal(latest.bundlesTruncated, undefined);
  assert.equal(latest.assertions.length, 500);
  assert.equal(latest.assertions[0].status, "UNKNOWN");
  assert.ok(latest.assertions[0].expected.length <= 500);
  assert.ok(latest.assertions[0].actual.length <= 500);
  assert.ok(latest.assertions[0].source.length <= 500);
  assert.ok(latest.assertions[0].evidenceRef.length <= 500);
  assert.ok(latest.assertions[0].verifierVersion.length <= 500);
  assert.ok(latest.assertions[0].assertionId.length <= 500);
  assert.ok(latest.assertions[0].expected.endsWith("…"));
  assert.equal(latest.unresolvedEffects.length, 32);
  assert.ok(latest.unresolvedEffects[0].length <= 300);
  assert.ok(latest.missingAssertions[0].length <= 300);
  assert.notEqual(assertionTone(latest.assertions[0].status), "done");
  // Multiline evidence text keeps newlines (pre-wrap display) and CRLF -> LF.
  assert.equal(boundedEvidenceText("a\r\nb\tc"), "a\nb\tc");
  const c0 = boundedEvidenceText("a\u0000b\u0007c", 20);
  assert.equal(c0.includes("\u0000"), false);
  assert.equal(c0.includes("\u0007"), false);
  assert.equal(evidenceItemText({ id: "x", raw: "bytes" }), "x");
  assert.equal(evidenceItemText(42), "42");
  assert.equal(shortDigest("sha256:0123456789abcdef0123456789abcdef").length, 20);
});

test("Q10 empty/legacy responses and malformed payloads", () => {
  const empty = normalizeEvidenceBundles({
    schemaVersion: "1",
    taskId: "legacy-task",
    taskRev: "1",
    runId: null,
    bundles: [],
    truncated: false,
    rawArtifacts: ["bytes"],
  });
  assert.equal(empty.ok, true);
  assert.equal(empty.data.runId, null);
  assert.equal(empty.data.bundles.length, 0);
  assert.equal(latestEvidenceBundle(empty.data), null);
  assert.equal(empty.data.truncated, false);
  assert.equal(normalizeEvidenceBundles(null).ok, false);
  assert.equal(normalizeEvidenceBundles("bad").ok, false);
  // Non-boolean acceptanceEligible is never treated as eligible.
  const missingEligibility = sampleEvidence();
  delete missingEligibility.bundles[0].acceptanceEligible;
  const result = normalizeEvidenceBundles(missingEligibility);
  assert.equal(result.ok, true);
  assert.equal(result.data.bundles[0].acceptanceEligible, false);
  assert.equal(result.data.bundles[0].acceptanceEligibleKnown, false);
  const badStatuses = sampleEvidence();
  badStatuses.bundles[0].assertions = [{ assertionId: "A", status: "GREEN", expected: "", actual: "" }];
  const grouped = groupAssertions(normalizeEvidenceBundles(badStatuses).data.bundles[0]);
  assert.equal(grouped.counts.UNKNOWN, 1);
  assert.equal(grouped.counts.PASS, 0);
});

test("TaskSummary.instructionPreview title priority (sync)", () => {
  const task = {
    taskId: "task-7",
    rev: 3,
    instructionPreview: "Preview line\nsecond",
    issueOrigin: null,
  };
  // Preview is used before detail/cache/id.
  assert.deepEqual(deriveTaskTitle(task), { title: "Preview line second", source: "preview" });
  assert.deepEqual(
    deriveTaskTitle(task, { detail: { goal: { instructionRef: "Detail line" } } }),
    { title: "Preview line second", source: "preview" }
  );
  // Issue title still wins over preview.
  assert.equal(
    deriveTaskTitle({
      ...task,
      issueOrigin: {
        provider: "github",
        repo: "octo/demo",
        issueNumber: 4,
        issueUrl: "https://github.com/octo/demo/issues/4",
        title: "Issue title",
      },
    }).source,
    "issue"
  );
  // Missing preview falls through to detail/cache/id as before.
  const noPreview = { taskId: "task-8", rev: 1, instructionPreview: null };
  assert.equal(deriveTaskTitle(noPreview).source, "id");
  assert.equal(
    deriveTaskTitle(noPreview, { detail: { goal: { instructionRef: "Detail line" } } }).source,
    "detail"
  );
  assert.equal(deriveTaskTitle(noPreview, { cachedTitle: "Cached line" }).source, "cache");
});

test("Stage 2 zh/en i18n keys exist, are distinct where truthfulness matters, and keep raw enums in data", () => {
  const stage2Keys = [
    "sopTitle",
    "sopSourceProjection",
    "sopSourceUnavailable",
    "sopLoading",
    "sopRetry",
    "sopStagesTitle",
    "sopGatesTitle",
    "sopEvidenceRefsTitle",
    "sopActionsTitle",
    "sopActorUser",
    "sopActionAvailable",
    "sopActionUnavailable",
    "sopTitleContractNote",
    "sopDegradedLegacy",
    "sopDegradedUnsupported",
    "sopStateActive",
    "sopStateLegacyUnavailable",
    "sopStateUnsupportedSopRef",
    "sopStateConflict",
    "sopStateBlocked",
    "sopStateDone",
    "sopStagePassed",
    "sopStageActive",
    "sopStageWaiting",
    "sopStageUnverified",
    "sopStageNotStarted",
    "sopStageBlocked",
    "sopStageNotObservable",
    "sopStageUnknown",
    "sopGatePass",
    "sopGateWaiting",
    "sopGateFail",
    "sopGateUnknown",
    "sopGateConflict",
    "sopGateNotApplicable",
    "sopExitPass",
    "sopExitUnverified",
    "sopExitNotObservable",
    "sopEvidenceRefPass",
    "sopEvidenceRefUnverified",
    "evidenceTitle",
    "evidenceLoading",
    "evidenceEmpty",
    "evidenceErrorTitle",
    "evidenceRetry",
    "evidenceEligible",
    "evidenceNotEligible",
    "evidenceDigest",
    "evidenceTruncated",
    "evidenceAssertionsTitle",
    "evidenceAssertionsNone",
    "evidenceAssertionPass",
    "evidenceAssertionFail",
    "evidenceAssertionUnknown",
    "evidenceExpected",
    "evidenceActual",
    "evidenceSource",
    "evidenceEvidenceRef",
    "evidenceVerifier",
    "evidenceUnresolvedTitle",
    "evidenceMissingTitle",
    "sopTruncated",
  ];
  for (const key of stage2Keys) {
    assert.equal(typeof STRINGS.en[key], "string", `en ${key}`);
    assert.equal(typeof STRINGS.zh[key], "string", `zh ${key}`);
    assert.ok(STRINGS.en[key].length > 0, `en ${key}`);
    assert.ok(STRINGS.zh[key].length > 0, `zh ${key}`);
  }
  // UNVERIFIED must be textually distinct from PASSED in both locales.
  assert.notEqual(STRINGS.en.sopStageUnverified, STRINGS.en.sopStagePassed);
  assert.notEqual(STRINGS.zh.sopStageUnverified, STRINGS.zh.sopStagePassed);
  assert.notEqual(STRINGS.en.sopExitUnverified, STRINGS.en.sopExitPass);
  assert.notEqual(STRINGS.en.sopEvidenceRefUnverified, STRINGS.en.sopEvidenceRefPass);
  assert.notEqual(STRINGS.en.evidenceAssertionUnknown, STRINGS.en.evidenceAssertionPass);
  // Legacy copy is explicit in both locales.
  assert.match(STRINGS.en.sopDegradedLegacy, /legacy/i);
  assert.match(STRINGS.zh.sopDegradedLegacy, /旧版/);
  assert.match(STRINGS.en.evidenceEmpty, /No evidence bundles/i);
  assert.match(STRINGS.zh.evidenceEmpty, /证据包/);
  const tZh = createTranslator("zh");
  assert.notEqual(tZh("sopStageUnverified"), tZh("sopStagePassed"));
  // No stale "Compiled: 0" / Stage-1A placeholder claims survive in Stage 2 copy.
  for (const value of [...Object.values(STRINGS.en), ...Object.values(STRINGS.zh)]) {
    if (typeof value === "string") assert.equal(value.includes("Compiled: 0"), false);
  }
});

test("panel signatures ignore volatile fields and track visible content", () => {
  const base = normalizeSopProjection(sampleSop()).data;
  const baseSig = sopContentSignature(base);
  assert.ok(baseSig.length > 0);
  // evaluatedAt/factsCursor/taskRev change on every evaluation without changing
  // what the panel displays; the 5s refresh must not rebuild the DOM for these.
  const volatile = clone(base);
  volatile.evaluatedAt = "2026-12-24T11:59:59Z";
  volatile.factsCursor = "facts-100";
  volatile.taskRev = "99";
  assert.equal(sopContentSignature(volatile), baseSig);
  assert.equal(sopContentSignature(base, { truncated: false }), baseSig);
  assert.notEqual(sopContentSignature(base, { truncated: true }), baseSig);
  // Visible changes must produce a new signature so the panel updates.
  const mutations = [
    (d) => { d.sopState = "DONE"; },
    (d) => { d.profile = "other-profile"; },
    (d) => { d.stages[4].state = "PASSED"; },
    (d) => { d.stages[4].title = "Implement (updated)"; },
    (d) => { d.currentStage = { stageId: "S50", title: "Correction", state: "WAITING" }; },
    (d) => { d.gates[1].status = "PASS"; },
    (d) => { d.evidenceRefs[0].status = "FAIL"; },
    (d) => { d.allowedActions[0].available = false; },
    (d) => { d.run.runId = "run-2"; },
    (d) => { d.plan.planRef = "S2"; },
    (d) => { d.blockedReason = { code: "LEASE_EXPIRED", message: "expired" }; },
    (d) => { d.degraded = { code: "LEGACY_UNAVAILABLE", message: "legacy" }; },
  ];
  for (const mutate of mutations) {
    const changed = clone(base);
    mutate(changed);
    assert.notEqual(sopContentSignature(changed), baseSig);
  }
  // Evidence signature: all displayed bundle/assertion fields are semantic;
  // taskRev is not displayed and is excluded.
  const evidence = normalizeEvidenceBundles(sampleEvidence()).data;
  const evBase = evidenceContentSignature(evidence);
  assert.ok(evBase.length > 0);
  const evVolatile = clone(evidence);
  evVolatile.taskRev = "99";
  assert.equal(evidenceContentSignature(evVolatile), evBase);
  const evMutations = [
    (d) => { d.bundles[0].acceptanceEligible = false; },
    (d) => { d.bundles[0].digest = "sha256:changed"; },
    (d) => { d.bundles[0].assertions[1].status = "UNKNOWN"; },
    (d) => { d.bundles[0].assertions[0].expected = "changed expected"; },
    (d) => { d.bundles[0].unresolvedEffects = ["new effect"]; },
    (d) => { d.truncated = true; },
    (d) => { d.bundles.push(clone(d.bundles[0])); },
  ];
  for (const mutate of evMutations) {
    const changed = clone(evidence);
    mutate(changed);
    assert.notEqual(evidenceContentSignature(changed), evBase);
  }
});

test("acceptanceEligibleKnown:false renders Unknown eligibility, never not-eligible", () => {
  const unknown = { acceptanceEligible: false, acceptanceEligibleKnown: false };
  assert.equal(evidenceEligibilityState(unknown), "unknown");
  assert.equal(evidenceEligibilityLabelKey(unknown), "evidenceEligibilityUnknown");
  assert.equal(evidenceEligibilityTone(unknown), "idle");
  assert.equal(evidenceEligibleAttr(unknown), "unknown");
  assert.equal(evidenceEligibilityState({}), "unknown");
  assert.equal(evidenceEligibilityState({ acceptanceEligible: "yes" }), "unknown");
  assert.equal(evidenceEligibilityState(null), "unknown");
  const eligible = { acceptanceEligible: true, acceptanceEligibleKnown: true };
  assert.equal(evidenceEligibilityState(eligible), "eligible");
  assert.equal(evidenceEligibilityLabelKey(eligible), "evidenceEligible");
  assert.equal(evidenceEligibilityTone(eligible), "done");
  assert.equal(evidenceEligibleAttr(eligible), "true");
  const notEligible = { acceptanceEligible: false, acceptanceEligibleKnown: true };
  assert.equal(evidenceEligibilityState(notEligible), "not-eligible");
  assert.equal(evidenceEligibilityLabelKey(notEligible), "evidenceNotEligible");
  assert.equal(evidenceEligibilityTone(notEligible), "warning");
  assert.equal(evidenceEligibleAttr(notEligible), "false");
  // Legacy normalized bundles without the Known flag still infer from a
  // boolean, but a missing/non-boolean acceptanceEligible normalizes to
  // Known:false -> Unknown (not "Not acceptance eligible").
  assert.equal(
    evidenceEligibilityState({ acceptanceEligible: false }),
    "not-eligible"
  );
  const raw = sampleEvidence();
  delete raw.bundles[0].acceptanceEligible;
  const normalized = normalizeEvidenceBundles(raw).data.bundles[0];
  assert.equal(normalized.acceptanceEligible, false);
  assert.equal(normalized.acceptanceEligibleKnown, false);
  assert.equal(evidenceEligibilityState(normalized), "unknown");
  assert.notEqual(evidenceEligibilityLabelKey(normalized), "evidenceNotEligible");
});

test("Q10 normalizer retains valid content refs and drops malformed refs", () => {
  const raw = sampleEvidence();
  const ref = "a".repeat(64);
  raw.bundles[0].contentRef = ref;
  raw.bundles[0].contentDigest = `sha256:${ref}`;
  raw.bundles[0].contentSizeBytes = 1234;
  raw.bundles[0].contentKind = "evidence.bundle";
  raw.bundles[0].contentMediaType = "application/json";
  raw.bundles[0].assertions[0].contentRef = ref;
  raw.bundles[0].assertions[0].contentDigest = `sha256:${ref}`;
  raw.bundles[0].assertions[0].contentSizeBytes = 600;
  raw.bundles[0].assertions[0].contentKind = "evidence.assertion";
  raw.bundles[0].assertions[0].contentMediaType = "application/json";
  raw.bundles[0].assertions[1].contentRef = "not-a-valid-ref";
  const normalized = normalizeEvidenceBundles(raw).data.bundles[0];
  assert.equal(normalized.contentRef, ref);
  assert.equal(normalized.contentDigest, `sha256:${ref}`);
  assert.equal(normalized.contentSizeBytes, 1234);
  assert.equal(normalized.contentKind, "evidence.bundle");
  assert.equal(normalized.contentMediaType, "application/json");
  assert.equal(normalized.assertions[0].contentRef, ref);
  assert.equal(normalized.assertions[0].contentSizeBytes, 600);
  assert.equal(normalized.assertions[0].contentKind, "evidence.assertion");
  assert.equal(normalized.assertions[1].contentRef, "");
  assert.equal(normalized.assertions[1].contentSizeBytes, null);
});

test("CJK stage titles are detected as contract data (no hardcoded names)", () => {
  assert.equal(hasCjkText("Implement"), false);
  assert.equal(hasCjkText("实现"), true);
  assert.equal(hasCjkText(""), false);
  assert.equal(hasCjkText(null), false);
  const english = normalizeSopProjection(sampleSop()).data;
  assert.equal(sopHasContractCjkTitles(english), false);
  const chineseStage = clone(sampleSop());
  chineseStage.stages[4].title = "实现";
  assert.equal(sopHasContractCjkTitles(normalizeSopProjection(chineseStage).data), true);
  const chineseCurrent = clone(sampleSop());
  chineseCurrent.currentStage.title = "验收";
  assert.equal(sopHasContractCjkTitles(normalizeSopProjection(chineseCurrent).data), true);
  assert.equal(sopHasContractCjkTitles(null), false);
  // Title note copy is explicit in both locales and never invents stage names.
  assert.match(STRINGS.en.sopTitleContractNote, /contract data/i);
  assert.match(STRINGS.zh.sopTitleContractNote, /契约数据/);
});

test("task-131 Q9 FINAL/A1 expiry + CONFLICT shapes render as returned; Q10 additive flags are ignored", () => {
  // FINAL expired/revoked/superseded: sopState stays ACTIVE, S70 UNVERIFIED,
  // blockedReason carries the code, S70 gates FAIL, no advisory actions.
  const finalExpired = sampleSop();
  finalExpired.sopState = "ACTIVE";
  finalExpired.currentStage = { stageId: "S70", title: "Final approval", state: "UNVERIFIED" };
  finalExpired.blockedReason = { code: "APPROVAL_EXPIRED", message: "FINAL approval expired" };
  finalExpired.allowedActions = [];
  finalExpired.gates = [
    { gateId: "E-S70-S80", from: "S70", to: "S80", kind: "APPROVAL", status: "FAIL", refs: [], reasonCode: "APPROVAL_EXPIRED" },
    { gateId: "E-S70-S40", from: "S70", to: "S40", kind: "APPROVAL", status: "FAIL", refs: [], reasonCode: "APPROVAL_EXPIRED" },
  ];
  const finalData = normalizeSopProjection(finalExpired).data;
  assert.equal(finalData.sopState, "ACTIVE");
  assert.equal(finalData.currentStage.stageId, "S70");
  assert.equal(finalData.currentStage.state, "UNVERIFIED");
  assert.notEqual(stageStateTone(finalData.currentStage.state), "done");
  assert.equal(finalData.blockedReason.code, "APPROVAL_EXPIRED");
  assert.deepEqual(finalData.gates.map((g) => g.status), ["FAIL", "FAIL"]);
  assert.deepEqual(finalData.allowedActions, []);
  assert.equal(sopStateTone(finalData.sopState), "running");
  // A1 expired/revoked in WAITING_DECISION: S50 UNVERIFIED + blockedReason.
  const a1Expired = sampleSop();
  a1Expired.sopState = "ACTIVE";
  a1Expired.currentStage = { stageId: "S50", title: "Correction approval", state: "UNVERIFIED" };
  a1Expired.blockedReason = { code: "APPROVAL_REVOKED", message: "A1 approval revoked" };
  a1Expired.allowedActions = [];
  a1Expired.gates = [
    { gateId: "E-S50-S40", from: "50", to: "S40", kind: "APPROVAL", status: "FAIL", refs: [], reasonCode: "APPROVAL_REVOKED" },
    { gateId: "E-S50-S00", from: "S50", to: "S00", kind: "APPROVAL", status: "FAIL", refs: [], reasonCode: "APPROVAL_REVOKED" },
  ];
  const a1Data = normalizeSopProjection(a1Expired).data;
  assert.equal(a1Data.currentStage.stageId, "S50");
  assert.equal(a1Data.currentStage.state, "UNVERIFIED");
  assert.equal(a1Data.blockedReason.code, "APPROVAL_REVOKED");
  assert.equal(a1Data.allowedActions.length, 0);
  // CONFLICT coherence: current null, blockedReason SOP_CONFLICT, UNVERIFIED
  // stages and CONFLICT gates are passed through verbatim.
  const conflict = sampleSop();
  conflict.sopState = "CONFLICT";
  conflict.currentStage = null;
  conflict.blockedReason = { code: "SOP_CONFLICT", message: "Ambiguous latest evidence bundle" };
  conflict.stages = conflict.stages.map((stage) => ({
    ...stage,
    state: ["PASSED", "ACTIVE", "WAITING"].includes(stage.state) ? "UNVERIFIED" : stage.state,
  }));
  conflict.gates = conflict.gates.map((gate) => ({
    ...gate,
    status: gate.status === "NOT_APPLICABLE" ? "NOT_APPLICABLE" : "CONFLICT",
    reasonCode: gate.status === "NOT_APPLICABLE" ? gate.reasonCode : "SOP_CONFLICT",
  }));
  conflict.evidenceRefs = conflict.evidenceRefs.map((ref) => ({ ...ref, status: "UNKNOWN" }));
  conflict.allowedActions = [];
  const conflictData = normalizeSopProjection(conflict).data;
  assert.equal(conflictData.sopState, "CONFLICT");
  assert.equal(conflictData.currentStage, null);
  assert.equal(conflictData.blockedReason.code, "SOP_CONFLICT");
  assert.equal(conflictData.stages[0].state, "UNVERIFIED");
  assert.equal(conflictData.stages[2].state, "NOT_OBSERVABLE");
  assert.equal(conflictData.gates[0].status, "CONFLICT");
  assert.equal(conflictData.gates[0].reasonCode, "SOP_CONFLICT");
  assert.equal(conflictData.evidenceRefs[0].status, "UNKNOWN");
  assert.notEqual(sopStateTone("CONFLICT"), "done");
  // Q10 additive truncation markers (task-131) are ignored safely: existing
  // `truncated` semantics and text bounds remain; newlines are preserved.
  const rawEvidence = sampleEvidence();
  rawEvidence.contentTruncated = true;
  rawEvidence.bundles[0].projectionTruncated = true;
  rawEvidence.bundles[0].assertionsTruncated = true;
  rawEvidence.bundles[0].unresolvedEffectsTruncated = true;
  rawEvidence.bundles[0].missingAssertionsTruncated = true;
  rawEvidence.bundles[0].assertions[0].expected = "line one\nline two\nline three";
  rawEvidence.bundles[0].assertions[0].truncatedFields = ["expected"];
  const ev = normalizeEvidenceBundles(rawEvidence);
  assert.equal(ev.ok, true);
  assert.equal(ev.data.truncated, false);
  assert.equal(ev.data.bundles[0].assertions[0].expected, "line one\nline two\nline three");
  const evSerialized = JSON.stringify(ev.data);
  for (const key of [
    "contentTruncated",
    "projectionTruncated",
    "assertionsTruncated",
    "unresolvedEffectsTruncated",
    "missingAssertionsTruncated",
    "truncatedFields",
  ]) {
    assert.equal(evSerialized.includes(key), false, key);
  }
});

// Async check: TaskSummary preview rows must not trigger detail-cache fetches.
let asyncFailed = 0;
try {
  let fetches = 0;
  const cache = createDetailCache({
    loader: async () => {
      fetches += 1;
      return { taskId: "task-9", rev: 1, goal: { instructionRef: "Fetched line" } };
    },
  });
  const rows = [
    { taskId: "task-7", rev: 3, instructionPreview: "Preview line" },
    { taskId: "task-9", rev: 1 },
    {
      taskId: "task-10",
      rev: 1,
      issueOrigin: {
        provider: "github",
        repo: "octo/demo",
        issueNumber: 4,
        issueUrl: "https://github.com/octo/demo/issues/4",
        title: "Issue title",
      },
    },
  ];
  const results = await cache.ensure(rows);
  assert.equal(fetches, 1);
  assert.equal(results.length, 1);
  assert.equal(results[0].taskId, "task-9");
  assert.equal(cache.titleFor(rows[0]).source, "preview");
  assert.equal(cache.titleFor(rows[2]).source, "issue");
} catch (error) {
  asyncFailed += 1;
  process.stderr.write(`not ok - async TaskSummary title/cache check\n${error && error.stack ? error.stack : error}\n`);
}

if (failures || asyncFailed) {
  process.stderr.write(`${failures + asyncFailed} stage 2 behaviour check(s) failed\n`);
  process.exitCode = 1;
} else {
  process.stdout.write(`${tests.length + 1} stage 2 behaviour checks passed\n`);
}
