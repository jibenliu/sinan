/*
 * Stage 1B wizard pure-module checks (Node, no DOM/browser dependencies).
 * Covers lossless Goal mapping, compiler normalization, preflight blockers,
 * fallback, scenario prefill, key matrix/create body and draft round-trips.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  GOAL_KEYS,
  applyCompilerResult,
  buildCreateRequest,
  classifyObjectRef,
  cloneJson,
  compileBaseGoal,
  createEmptyDraft,
  draftFromScenarioPack,
  fallbackDraft,
  inferAcceptanceRefs,
  mergeManualRequirements,
  nextClientTaskId,
  normalizeMultilineText,
  normalizeCompilerResponse,
  preflight,
  restoreDraft,
  scenarioPolicy,
  scopeGoalToScenario,
  serializeDraft,
  summarizeDraft,
} from "../console/core/goal.js";
import * as prefs from "../console/core/prefs.js";
import { createTranslator } from "../console/core/i18n.js";
import { createWizardEvents } from "../console/wizard/events.js";
import { createAgentDraft } from "../console/wizard/agent-draft.js";
import { createNodePicker } from "../console/wizard/nodes.js";
import { createWizardPreflight } from "../console/wizard/preflight.js";
import { createSubmissionState, createTaskSubmission } from "../console/wizard/submit.js";
import {
  deliveryAcceptanceCatalog,
  hasAnalysisChecks,
  hasCodeStarter,
  hasDocumentStarter,
  hasGeneralCode,
  validCodePath,
  suggestedCodeFile,
} from "../console/wizard/simple/acceptance.js";
import {
  createSimpleMode,
  deliveryMaterialPolicy,
  deliveryProfileFor,
  deliveryProfileSourceRef,
  isValidDeliveryOutputPath,
  normalizeDeliveryProfiles,
  renderDeliveryDirective,
} from "../console/wizard/simple.js";

const tests = [];
function test(name, fn) {
  tests.push({ name, fn });
}

const DUAL_PACK = {
  schemaVersion: "1",
  id: "dual-approval",
  version: "1.0.0",
  name: "Dual approval change",
  description: "Two-approver quorum for a controlled page edit.",
  riskLevel: "HIGH",
  tags: ["frontend", "dual-approval"],
  defaultInstruction:
    "只修改前端页面 web/index.html；禁止修改受保护存储 ac/store.py。完成后通过 AC01 验证；需要两位审批人批准。",
  goalTemplate: {
    instructionRef:
      "只修改前端页面 web/index.html；禁止修改受保护存储 ac/store.py。完成后通过 AC01 验证；需要两位审批人批准。",
    allow: [
      {
        clauseId: "C-ALLOW-1",
        sourceRef: "scenario:dual-approval@1.0.0#goalTemplate",
        subject: "DEVELOPMENT",
        polarity: "ALLOW",
        objectRef: "path:web/index.html",
        action: "write",
        phase: "IMPLEMENT",
        conditions: [
          "only inside the isolated workspace",
          "protected files must remain unchanged",
        ],
        exceptions: [],
        verification: "AC01",
      },
    ],
    deny: [
      {
        clauseId: "C-DENY-1",
        sourceRef: "scenario:dual-approval@1.0.0#goalTemplate",
        subject: "DEVELOPMENT",
        polarity: "DENY",
        objectRef: "path:ac/store.py",
        action: "write",
        phase: "IMPLEMENT",
        conditions: [],
        exceptions: [],
        verification: "AC01",
      },
    ],
    acceptanceRefs: ["AC01"],
    sourceRefs: [{ ref: "scenario:dual-approval@1.0.0", locator: "goalTemplate" }],
  },
  approvalPolicy: {
    correction: "required",
    final: "required",
    makerChecker: true,
    requiredApprovals: 2,
  },
  acceptanceNote: "AC01 placeholder",
};

const READONLY_PACK = {
  id: "read-only-query",
  version: "1.0.0",
  name: "Read-only query",
  defaultInstruction: "只读查询现有业务数据，禁止写回业务数据或排序字段；通过 AC01 验证。",
  goalTemplate: {
    instructionRef: "只读查询现有业务数据，禁止写回业务数据或排序字段；通过 AC01 验证。",
    allow: [],
    deny: [
      {
        clauseId: "C-DENY-1",
        sourceRef: "scenario:read-only-query@1.0.0#goalTemplate",
        subject: "RUNTIME",
        polarity: "DENY",
        objectRef: "datastore:business-rows",
        action: "write",
        phase: "RUNTIME",
        conditions: ["no query writeback"],
        exceptions: [],
      },
    ],
    acceptanceRefs: ["AC01"],
    sourceRefs: [{ ref: "scenario:read-only-query@1.0.0", locator: "goalTemplate" }],
  },
  approvalPolicy: { correction: "required", final: "required", makerChecker: false },
};

const REQUIREMENT = 'Update the page copy in web/index.html. Do not modify ac/store.py. Verify with AC01.';

function validCustomDraft(overrides = {}) {
  const draft = createEmptyDraft({ projectId: "P9", clientTaskId: "ui-task-test-0001" });
  draft.requirement = REQUIREMENT;
  draft.goal = {
    instructionRef: REQUIREMENT,
    allow: [
      {
        clauseId: "C-ALLOW-1",
        sourceRef: "requirement#chars:0-40",
        subject: "DEVELOPMENT",
        polarity: "ALLOW",
        objectRef: "path:web/index.html",
        action: "write",
        phase: "IMPLEMENT",
        conditions: ["only inside the isolated workspace"],
        exceptions: [],
      },
    ],
    deny: [
      {
        clauseId: "C-DENY-1",
        sourceRef: "requirement#chars:41-68",
        subject: "DEVELOPMENT",
        polarity: "DENY",
        objectRef: "path:ac/store.py",
        action: "write",
        phase: "IMPLEMENT",
        conditions: [],
        exceptions: [],
      },
    ],
    acceptanceRefs: ["AC01"],
    sourceRefs: [{ ref: "requirement", locator: "chars:0-91" }],
  };
  draft.execution = {
    nodeId: "N10",
    harness: "codex",
    harnessExplicit: true,
    harnessSource: "explicit",
    mode: "MANAGED_WRITE",
    capabilityRef: "K1",
    sopRef: "timeline-change@1",
  };
  draft.selectedNodeId = "N10";
  return Object.assign(draft, overrides);
}

function fakeStorage() {
  const map = new Map();
  return {
    map,
    get length() {
      return map.size;
    },
    key(index) {
      return [...map.keys()][index] ?? null;
    },
    getItem(key) {
      return map.has(key) ? map.get(key) : null;
    },
    setItem(key, value) {
      map.set(String(key), String(value));
    },
    removeItem(key) {
      map.delete(String(key));
    },
    clear() {
      map.clear();
    },
  };
}

test("draft: empty draft starts with no harness/node (explicit selection required) and safe rotated ids", () => {
  const defaults = {
    nodeId: "N10",
    harness: "codex",
    mode: "MANAGED_WRITE",
    capabilityRef: "K1",
    sopRef: "timeline-change@1",
  };
  const draft = createEmptyDraft({ projectId: "P9", actor: "alice", defaults });
  assert.equal(draft.step, 1);
  assert.equal(draft.projectId, "P9");
  // Explicit harness requirement: defaults never supply harness/node; new tasks
  // start unselected even if defaults carry legacy values.
  assert.equal(draft.execution.nodeId, "");
  assert.equal(draft.execution.harness, "");
  assert.equal(draft.execution.harnessExplicit, false);
  assert.equal(draft.execution.harnessSource, "");
  assert.equal(draft.selectedNodeId, "");
  assert.equal(draft.execution.mode, "MANAGED_WRITE");
  assert.equal(draft.execution.sopRef, "timeline-change@1");
  assert.deepEqual(draft.goal.allow, []);
  assert.equal(draft.customMakerChecker, false);
  assert.equal(draft.requiredApprovals, 1);
  const id1 = nextClientTaskId("", () => "abcdef0123456789");
  assert.equal(id1, "ui-task-abcdef01-23456789");
  assert.notEqual(id1, "ui-task-previous");
  assert.notEqual(nextClientTaskId(id1, () => "fedcba9876543210"), id1);
  for (let i = 0; i < 12; i += 1) {
    assert.match(nextClientTaskId("", () => `${i}${"x".repeat(20)}${i}`), /^ui-task-[A-Za-z0-9]{8}-[A-Za-z0-9]{8}$/);
  }
  assert.match(nextClientTaskId(""), /^ui-task-\w/);
});

test("scenario: dual-approval prefill is lossless and policy-authoritative", () => {
  const draft = draftFromScenarioPack(DUAL_PACK, { defaults: { nodeId: "N10" } });
  assert.equal(draft.scenarioPackId, "dual-approval");
  assert.equal(draft.scenarioPackVersion, "1.0.0");
  assert.equal(draft.requirement, DUAL_PACK.defaultInstruction);
  assert.equal(draft.goal.instructionRef, DUAL_PACK.defaultInstruction);
  assert.equal(draft.goal.allow[0].objectRef, "path:web/index.html");
  assert.equal(draft.goal.deny[0].objectRef, "path:ac/store.py");
  assert.deepEqual(draft.goal.acceptanceRefs, ["AC01"]);
  assert.deepEqual(draft.goal.sourceRefs, [
    { ref: "scenario:dual-approval@1.0.0", locator: "goalTemplate" },
  ]);
  assert.equal(draft.goal.allow[0].verification, "AC01");
  assert.equal(draft.goal.allow[0].conditions[1], "protected files must remain unchanged");
  assert.equal(draft.compiler.source, "scenario");
  assert.equal(preflight(draft, { scenarioPack: DUAL_PACK }).ok, true);
  const policy = scenarioPolicy(DUAL_PACK);
  assert.equal(policy.makerChecker, true);
  assert.equal(policy.requiredApprovals, 2);
});

test("key matrix: plain, maker-checker, quorum and scenario pack keys + body", () => {
  const plain = validCustomDraft();
  const reqPlain = buildCreateRequest(plain, { defaults: { projectId: "P9" } });
  assert.equal(reqPlain.ok, true);
  assert.equal(reqPlain.idempotencyKey, "ui-task:ui-task-test-0001");
  assert.equal(reqPlain.body.approvalPolicy, undefined);
  assert.equal(reqPlain.body.scenarioPackId, undefined);
  assert.deepEqual(Object.keys(reqPlain.body).sort(), [
    "capabilityRef",
    "clientTaskId",
    "goal",
    "harness",
    "mode",
    "nodeId",
    "projectId",
    "sopRef",
  ]);
  assert.deepEqual(reqPlain.body.goal, plain.goal);
  assert.equal(reqPlain.body.harness, "codex");
  const reqMeta = buildCreateRequest(plain, {
    defaults: { projectId: "P9" },
    executionMeta: {
      deliveryType: "analysis",
      workspaceMode: "git_worktree",
      developmentSession: "iter-1",
    },
  });
  assert.equal(reqMeta.ok, true);
  assert.equal(reqMeta.body.deliveryType, "analysis");
  assert.equal(reqMeta.body.workspaceMode, "git_worktree");
  assert.equal(reqMeta.body.developmentSession, "iter-1");
  const reqBadMeta = buildCreateRequest(plain, {
    defaults: { projectId: "P9" },
    executionMeta: {
      deliveryType: "unknown",
      workspaceMode: "direct",
      developmentSession: "bad session",
    },
  });
  assert.equal(reqBadMeta.body.deliveryType, undefined);
  assert.equal(reqBadMeta.body.workspaceMode, undefined);
  assert.equal(reqBadMeta.body.developmentSession, undefined);

  for (const count of [1, 2, 3, 4, 5]) {
    const draft = validCustomDraft({
      customMakerChecker: true,
      requiredApprovals: count,
      clientTaskId: `ui-task-quorum-${count}`,
    });
    const req = buildCreateRequest(draft);
    assert.equal(req.ok, true);
    if (count === 1) {
      assert.equal(req.idempotencyKey, `ui-task:ui-task-quorum-1:maker-checker:required`);
      assert.deepEqual(req.body.approvalPolicy, { makerChecker: true });
    } else {
      assert.equal(
        req.idempotencyKey,
        `ui-task:ui-task-quorum-${count}:maker-checker:required:approvals:${count}`
      );
      assert.deepEqual(req.body.approvalPolicy, {
        makerChecker: true,
        requiredApprovals: count,
      });
    }
    assert.equal(req.effectivePolicy.makerChecker, true);
    assert.equal(req.effectivePolicy.requiredApprovals, count);
  }
  // Out-of-range quorum clamps to 1 (never invents 0 or 6 approvers).
  const clamped = buildCreateRequest(
    validCustomDraft({ customMakerChecker: true, requiredApprovals: 9, clientTaskId: "ui-task-clamp" })
  );
  assert.equal(clamped.idempotencyKey, "ui-task:ui-task-clamp:maker-checker:required");
  assert.deepEqual(clamped.body.approvalPolicy, { makerChecker: true });

  // Scenario pack ignores custom maker-checker flags and never sends approvalPolicy.
  const scenarioDraft = validCustomDraft({
    scenarioPackId: "dual-approval",
    scenarioPackVersion: "1.0.0",
    customMakerChecker: true,
    requiredApprovals: 4,
    clientTaskId: "ui-task-pack-01",
  });
  const reqPack = buildCreateRequest(scenarioDraft, { scenarioPack: DUAL_PACK });
  assert.equal(reqPack.ok, true);
  assert.equal(reqPack.idempotencyKey, "ui-task:ui-task-pack-01:dual-approval:1.0.0");
  assert.equal(reqPack.body.approvalPolicy, undefined);
  assert.equal(reqPack.body.scenarioPackId, "dual-approval");
  assert.equal(reqPack.body.scenarioPackVersion, "1.0.0");
  assert.equal(reqPack.policySource, "scenario");
  assert.equal(reqPack.effectivePolicy.requiredApprovals, 2);
  assert.equal(reqPack.effectivePolicy.makerChecker, true);

  // Unknown pack gives a deterministic error, not a silent downgrade.
  const missingPack = buildCreateRequest(
    validCustomDraft({ scenarioPackId: "gone-pack", clientTaskId: "ui-task-gone" }),
    { scenarioPack: null }
  );
  assert.equal(missingPack.ok, false);
  assert.ok(missingPack.errors.some((error) => error.code === "SCENARIO_UNAVAILABLE"));
});

test("compiler: suggestedGoal mapping preserves unknown fields, requirements and questions", () => {
  const raw = {
    schemaVersion: "1",
    compilerVersion: "goal-compiler/test",
    policy: "require-confirmation",
    requiresConfirmation: true,
    generatedAt: "2026-12-24T00:00:00Z",
    inputDigest: "sha256:abc",
    clauses: [
      {
        candidateId: "cand-1",
        kind: "ALLOW",
        polarity: "ALLOW",
        subject: "DEVELOPMENT",
        statement: "web/index.html may be modified",
        objectRef: "path:web/index.html",
        conditions: ["only inside the isolated workspace"],
        source: { kind: "EXPLICIT", quote: "Update web/index.html", start: 0, end: 20, derivedFrom: [] },
        confidence: "HIGH",
        requiresConfirmation: true,
        rationale: "explicit allow",
        xCandidateExtension: { kept: true },
      },
      {
        candidateId: "cand-2",
        kind: "REQUIREMENT",
        polarity: "REQUIRE",
        subject: "QUERY",
        statement: "read-only query runtime behavior",
        objectRef: null,
        conditions: ["read-only query runtime behavior"],
        source: { kind: "IMPLIED", quote: "", start: null, end: null, derivedFrom: ["cand-1"] },
        confidence: "MEDIUM",
        requiresConfirmation: true,
        rationale: "implied requirement",
      },
      {
        candidateId: "cand-3",
        kind: "ACCEPTANCE_REF",
        polarity: "REQUIRE",
        subject: "USER",
        statement: "AC01 acceptance",
        objectRef: null,
        conditions: [],
        source: { kind: "EXPLICIT", quote: "AC01", start: 80, end: 84, derivedFrom: [] },
        confidence: "HIGH",
        requiresConfirmation: true,
        rationale: "explicit AC ref",
      },
    ],
    unresolvedQuestions: [
      { questionId: "q-1", question: "Clarify scope?", reason: "UNMAPPED_OBJECT", relatedCandidateIds: ["cand-1"] },
    ],
    warnings: ["UNMAPPED_OBJECT: example warning"],
    suggestedGoal: {
      instructionRef: REQUIREMENT,
      allow: [
        {
          clauseId: "cand-1",
          sourceRef: "requirement#chars:0-20",
          subject: "DEVELOPMENT",
          polarity: "ALLOW",
          objectRef: "path:web/index.html",
          action: "write",
          phase: "IMPLEMENT",
          conditions: ["only inside the isolated workspace"],
          exceptions: [],
          xClauseExtension: "keep",
        },
      ],
      deny: [],
      acceptanceRefs: ["AC01"],
      sourceRefs: [{ ref: "requirement", locator: "chars:0-91" }],
      sopRef: "issue-intake@1",
      xGoalExtension: { note: "stay" },
    },
  };
  const parsed = normalizeCompilerResponse(raw);
  assert.equal(parsed.ok, true);
  assert.equal(parsed.clauses.length, 3);
  assert.equal(parsed.suggestedGoal.xGoalExtension.note, "stay");
  const mapped = applyCompilerResult(raw, { requirement: REQUIREMENT, actor: "alice@example.com" });
  assert.equal(mapped.ok, true);
  assert.equal(mapped.compiler.usedSuggestion, true);
  assert.equal(mapped.goal.xGoalExtension.note, "stay");
  assert.equal(mapped.goal.allow[0].xClauseExtension, "keep");
  assert.equal(mapped.goal.sopRef, "issue-intake@1");
  assert.equal(mapped.goal.allow[0].confirmedBy, "alice@example.com");
  assert.equal(mapped.goal.deny.length, 0);
  assert.deepEqual(mapped.goal.acceptanceRefs, ["AC01"]);
  assert.deepEqual(mapped.goal.sourceRefs, [{ ref: "requirement", locator: "chars:0-91" }]);
  assert.equal(mapped.requirements.length, 1);
  assert.equal(mapped.requirements[0].candidateId, "cand-2");
  assert.equal(mapped.acceptanceCandidates.length, 1);
  assert.match(mapped.acceptanceCandidates[0].source.quote, /AC01/);
  assert.equal(mapped.questions.length, 1);
  assert.equal(mapped.questions[0].reason, "UNMAPPED_OBJECT");
  assert.deepEqual(mapped.warnings, ["UNMAPPED_OBJECT: example warning"]);
  assert.equal(mapped.compilerCandidates[0].extras.xCandidateExtension.kept, true);
  // Unknown extension fields are preserved locally but block strict creation.
  const draft = validCustomDraft();
  draft.goal = mapped.goal;
  const pf = preflight(draft);
  assert.equal(pf.ok, false);
  const codes = pf.errors.map((error) => error.code);
  assert.ok(codes.includes("UNKNOWN_GOAL_FIELD"));
  assert.ok(codes.includes("UNKNOWN_CLAUSE_FIELD"));
  assert.equal(pf.errors.every((error) => error.fix && error.fix.step === 4), true);
});

test("compiler: builds a valid Goal when suggestedGoal is omitted", () => {
  const raw = {
    clauses: [
      {
        candidateId: "cand-1",
        kind: "ALLOW",
        polarity: "ALLOW",
        subject: "DEVELOPMENT",
        statement: "modify web/index.html",
        objectRef: "path:web/index.html",
        conditions: [],
        source: { kind: "EXPLICIT", quote: "只修改 web/index.html", start: 0, end: 12, derivedFrom: [] },
        confidence: "HIGH",
        requiresConfirmation: true,
        rationale: "explicit allow",
      },
      {
        candidateId: "cand-2",
        kind: "DENY",
        polarity: "DENY",
        subject: "DEVELOPMENT",
        statement: "protect ac/store.py",
        objectRef: "path:ac/store.py",
        conditions: [],
        source: { kind: "EXPLICIT", quote: "禁止修改 ac/store.py", start: 13, end: 28, derivedFrom: [] },
        confidence: "HIGH",
        requiresConfirmation: true,
        rationale: "explicit deny",
      },
    ],
    unresolvedQuestions: [],
    warnings: [],
  };
  const mapped = applyCompilerResult(raw, {
    requirement: "只修改 web/index.html，禁止修改 ac/store.py，通过 AC01 验证。",
    actor: "alice@example.com",
  });
  assert.equal(mapped.ok, true);
  assert.equal(mapped.compiler.usedSuggestion, false);
  assert.equal(mapped.goal.allow.length, 1);
  assert.equal(mapped.goal.deny.length, 1);
  assert.equal(mapped.goal.allow[0].objectRef, "path:web/index.html");
  assert.equal(mapped.goal.allow[0].clauseId, "C-ALLOW-1");
  assert.equal(mapped.goal.allow[0].polarity, "ALLOW");
  assert.equal(mapped.goal.allow[0].conditions[0], "only inside the isolated workspace");
  assert.equal(mapped.goal.deny[0].clauseId, "C-DENY-1");
  assert.equal(mapped.goal.deny[0].polarity, "DENY");
  assert.deepEqual(mapped.goal.acceptanceRefs, ["AC01"]);
  assert.deepEqual(mapped.goal.sourceRefs, [
    { ref: "requirement", locator: `chars:0-${"只修改 web/index.html，禁止修改 ac/store.py，通过 AC01 验证。".length}` },
  ]);
  const draft = validCustomDraft();
  draft.requirement = "只修改 web/index.html，禁止修改 ac/store.py，通过 AC01 验证。";
  draft.goal = mapped.goal;
  const pf = preflight(draft);
  assert.equal(pf.ok, true, JSON.stringify(pf.errors));
  // Missing AC in requirement => preflight blocks missing acceptance, draft still valid shape.
  const noAc = applyCompilerResult(raw, { requirement: "只修改 web/index.html，禁止修改 ac/store.py。" });
  draft.requirement = noAc.goal.instructionRef;
  draft.goal = noAc.goal;
  const pfNoAc = preflight(draft);
  assert.ok(pfNoAc.errors.some((error) => error.code === "MISSING_ACCEPTANCE"));
  assert.deepEqual(noAc.goal.acceptanceRefs, []);
});

test("compiler: malformed response and fallback keep input + infer refs without expanding", () => {
  assert.equal(normalizeCompilerResponse(null).ok, false);
  assert.equal(normalizeCompilerResponse("nope").ok, false);
  assert.equal(normalizeCompilerResponse({ clauses: "bad" }).ok, true);
  const draft = createEmptyDraft({
    projectId: "P9",
    clientTaskId: "ui-task-fallback-1",
    defaults: { nodeId: "N10" },
  });
  draft.requirement = "Change web/index.html heading. Verify with AC01.";
  draft.goal.instructionRef = draft.requirement;
  const fb = fallbackDraft(draft, {
    error: "HTTP 503 (SERVICE_UNAVAILABLE): compiler offline",
    requirement: draft.requirement,
  });
  assert.equal(fb.fallback, true);
  assert.equal(fb.compiler.source, "fallback");
  assert.equal(fb.compiler.ok, false);
  assert.match(fb.compiler.error, /compiler offline/);
  assert.equal(fb.requirement, draft.requirement);
  assert.equal(fb.goal.instructionRef, draft.requirement);
  assert.deepEqual(fb.goal.allow, []);
  assert.deepEqual(fb.goal.deny, []);
  assert.deepEqual(fb.goal.acceptanceRefs, ["AC01"]);
  assert.deepEqual(fb.goal.sourceRefs, [{ ref: "requirement", locator: `chars:0-${draft.requirement.length}` }]);
  assert.equal(preflight(fb).errors.some((e) => e.code === "NO_CLAUSES"), true);
  // Manual fallback path: add an explicit allow clause, then everything passes.
  fb.goal.allow.push({
    clauseId: "C-ALLOW-1",
    sourceRef: "requirement#chars:0-0",
    subject: "DEVELOPMENT",
    polarity: "ALLOW",
    objectRef: "path:web/index.html",
    action: "write",
    phase: "IMPLEMENT",
    conditions: [],
    exceptions: [],
  });
  const pf = preflight(fb);
  assert.equal(pf.ok, true, JSON.stringify(pf.errors));
  assert.ok(pf.warnings.some((w) => w.code === "COMPILER_FALLBACK"));
  // Explicit harness + node are required for create.
  assert.ok(buildCreateRequest(fb).errors.some((e) => e.code === "HARNESS_REQUIRED"));
  fb.execution = { ...fb.execution, harness: "codex", harnessExplicit: true, harnessSource: "explicit", nodeId: "N10" };
  fb.selectedNodeId = "N10";
  const req = buildCreateRequest(fb);
  assert.equal(req.ok, true);
  assert.equal(req.body.goal.allow[0].objectRef, "path:web/index.html");
  // Fallback from a previous valid goal keeps its clauses (never drops them).
  const previous = validCustomDraft();
  const fb2 = fallbackDraft(previous, { error: "timeout", requirement: previous.requirement });
  assert.equal(fb2.goal.allow.length, 1);
  assert.equal(fb2.goal.deny.length, 1);
  assert.equal(fb2.goal.acceptanceRefs[0], "AC01");
});

test("preflight: deterministic blockers for paths, conflicts, duplicates, acceptance and unknown fields", () => {
  const base = validCustomDraft();
  assert.equal(preflight(base).ok, true);
  const find = (draft, code, pack = null) =>
    preflight(draft, { scenarioPack: pack }).errors.find((error) => error.code === code);

  const outOfScope = validCustomDraft({
    goal: {
      ...base.goal,
      allow: [{ ...base.goal.allow[0], objectRef: "path:src/other.js" }],
    },
  });
  const scoped = find(outOfScope, "OUT_OF_SCOPE_PATH", DUAL_PACK);
  assert.ok(scoped, "allow outside pack scope must block");
  assert.equal(scoped.fix.step, 2);
  assert.equal(scoped.params.packId, "dual-approval");
  // Same clause is fine without a pack (custom relative path).
  assert.equal(preflight(outOfScope).ok, true);

  const conflict = validCustomDraft();
  conflict.goal.deny.push({ ...base.goal.deny[0], clauseId: "C-DENY-2", objectRef: "path:web/index.html" });
  const conflictErr = find(conflict, "ALLOW_DENY_CONFLICT");
  assert.ok(conflictErr);
  assert.equal(conflictErr.params.objectRef, "path:web/index.html");
  assert.deepEqual(conflictErr.params.allowClauseIds, ["C-ALLOW-1"]);
  assert.deepEqual(conflictErr.params.denyClauseIds, ["C-DENY-2"]);

  const dup = validCustomDraft();
  dup.goal.allow.push({ ...base.goal.allow[0], clauseId: "C-ALLOW-2" });
  assert.ok(find(dup, "DUPLICATE_OBJECT"));
  assert.ok(find(dup, "DUPLICATE_CLAUSE_ID") === undefined, "distinct clause ids are allowed");
  dup.goal.allow[1].clauseId = "C-ALLOW-1";
  assert.ok(find(dup, "DUPLICATE_CLAUSE_ID"));

  for (const [objectRef, code] of [
    ["path:/etc/passwd", "ABSOLUTE_PATH"],
    ["path:../outside.txt", "PATH_TRAVERSAL"],
    ["path:web/../secret", "PATH_TRAVERSAL"],
    ["path:*", "AMBIGUOUS_OBJECT"],
    ["who-knows", "AMBIGUOUS_OBJECT"],
    ["", "UNMAPPED_OBJECT"],
  ]) {
    const draft = validCustomDraft();
    draft.goal.allow = [{ ...base.goal.allow[0], objectRef }];
    draft.goal.deny = [];
    const error = find(draft, code);
    assert.ok(error, `${objectRef} should produce ${code}`);
    assert.equal(error.fix.step, 2);
  }
  assert.equal(classifyObjectRef("path:./web//index.html").kind, "ambiguous");
  assert.equal(classifyObjectRef("path:./web/index.html").normalized, "path:web/index.html");
  // Directory allow syntax (trailing slash) is preserved for the write guard.
  assert.equal(classifyObjectRef("path:src/pages/sop-agent/").kind, "path");
  assert.equal(classifyObjectRef("path:src/pages/sop-agent/").directory, true);
  assert.equal(classifyObjectRef("path:src/pages/sop-agent/").normalized, "path:src/pages/sop-agent/");
  assert.equal(classifyObjectRef("path:src/pages/sop-agent").directory, false);
  assert.equal(classifyObjectRef("path:web//").kind, "ambiguous");
  assert.equal(classifyObjectRef("datastore:business-rows").kind, "namespaced");

  const noAcceptance = validCustomDraft();
  noAcceptance.goal.acceptanceRefs = [];
  const accErr = find(noAcceptance, "MISSING_ACCEPTANCE");
  assert.ok(accErr);
  assert.deepEqual(accErr.fix, { step: 2, target: "acceptance" });

  const unknown = validCustomDraft();
  unknown.goal.xExtension = "keep";
  unknown.goal.allow[0].xClause = "keep";
  unknown.goal.sourceRefs[0].xRef = "keep";
  const unknownErrors = preflight(unknown).errors;
  assert.deepEqual(
    unknownErrors.map((error) => error.code).sort(),
    ["UNKNOWN_CLAUSE_FIELD", "UNKNOWN_GOAL_FIELD", "UNKNOWN_SOURCE_REF_FIELD"]
  );
  assert.equal(unknownErrors.every((error) => error.fix.step === 4 && error.fix.target === "advanced-json"), true);

  const noClauses = validCustomDraft();
  noClauses.goal.allow = [];
  noClauses.goal.deny = [];
  assert.ok(find(noClauses, "NO_CLAUSES"));
  // Guidance-only warnings keep create allowed.
  const guidance = validCustomDraft({ requirements: [{ candidateId: "r-1", statement: "Keep API stable" }] });
  const gpf = preflight(guidance);
  assert.equal(gpf.ok, true);
  assert.ok(gpf.warnings.some((w) => w.code === "REQUIREMENTS_GUIDANCE_ONLY"));
  // Unresolved questions are surfaced but do not fabricate blocking rules.
  const questions = validCustomDraft({
    questions: [{ questionId: "q-1", question: "Clarify?", reason: "UNMAPPED_OBJECT", relatedCandidateIds: [] }],
  });
  const qpf = preflight(questions);
  assert.equal(qpf.ok, true);
  assert.ok(qpf.warnings.some((w) => w.code === "UNRESOLVED_QUESTIONS"));
});

test("preflight: strict Goal contract fields (subjects, polarity, lists, refs, client id)", () => {
  const badSubject = validCustomDraft();
  badSubject.goal.allow[0].subject = "ROOT";
  assert.ok(preflight(badSubject).errors.some((e) => e.code === "CLAUSE_SUBJECT_INVALID"));
  const badPolarity = validCustomDraft();
  badPolarity.goal.allow[0].polarity = "DENY";
  assert.ok(preflight(badPolarity).errors.some((e) => e.code === "CLAUSE_POLARITY_INVALID"));
  const tooManyConditions = validCustomDraft();
  tooManyConditions.goal.allow[0].conditions = Array.from({ length: 17 }, (_, i) => `c${i}`);
  assert.ok(preflight(tooManyConditions).errors.some((e) => e.code === "CLAUSE_LIST_INVALID"));
  const badCondition = validCustomDraft();
  badCondition.goal.allow[0].conditions = ["ok", ""];
  assert.ok(preflight(badCondition).errors.some((e) => e.code === "CLAUSE_LIST_ITEM_INVALID"));
  const badAction = validCustomDraft();
  badAction.goal.allow[0].action = "";
  assert.ok(preflight(badAction).errors.some((e) => e.code === "CLAUSE_FIELD_INVALID"));
  const badSource = validCustomDraft();
  badSource.goal.sourceRefs = ["ok", { locator: "no-ref" }];
  assert.ok(preflight(badSource).errors.some((e) => e.code === "SOURCE_REF_INVALID"));
  const badAcceptance = validCustomDraft();
  badAcceptance.goal.acceptanceRefs = ["AC01", "AC01"];
  assert.ok(preflight(badAcceptance).errors.some((e) => e.code === "ACCEPTANCE_DUPLICATE"));
  const tooLong = validCustomDraft();
  tooLong.requirement = "x".repeat(8001);
  assert.ok(preflight(tooLong).errors.some((e) => e.code === "REQUIREMENT_TOO_LONG"));
  // Client id / node validation happens in buildCreateRequest.
  const badId = buildCreateRequest(validCustomDraft({ clientTaskId: "bad id with spaces" }));
  assert.equal(badId.ok, false);
  assert.ok(badId.errors.some((e) => e.code === "CLIENT_TASK_ID_INVALID"));
  const noNode = buildCreateRequest(validCustomDraft({ selectedNodeId: "", execution: { ...validCustomDraft().execution, nodeId: "" } }));
  assert.equal(noNode.ok, false);
  assert.ok(noNode.errors.some((e) => e.code === "NODE_REQUIRED"));
  const noAcceptance = buildCreateRequest(validCustomDraft({ goal: { ...validCustomDraft().goal, acceptanceRefs: [] } }));
  assert.equal(noAcceptance.ok, false);
  assert.ok(noAcceptance.errors.some((e) => e.code === "MISSING_ACCEPTANCE"));
});

test("draft: serialization, prefs storage and restore are lossless and server-data free", () => {
  const storage = fakeStorage();
  const previous = globalThis.localStorage;
  globalThis.localStorage = storage;
  try {
    const draft = draftFromScenarioPack(DUAL_PACK, { defaults: { nodeId: "N10" } });
    draft.clientTaskId = "ui-task-draft-0001";
    draft.goal.xExtension = { keep: true };
    draft.questions = [{ questionId: "q-1", question: "server data", reason: "X", relatedCandidateIds: [] }];
    draft.warnings = ["server warning"];
    draft.compilerCandidates = [{ candidateId: "cand-1", statement: "server", extras: {} }];
    draft.requirements = [{ candidateId: "r-1", statement: "Keep API stable", conditions: [] }];
    draft.execution.harness = "claude";
    draft.execution.harnessExplicit = true;
    draft.execution.harnessSource = "explicit";
    draft.execution.nodeId = "N10";
    draft.selectedNodeId = "N10";
    draft.step = 3;
    draft.customMakerChecker = true;
    draft.requiredApprovals = 3;
    draft.confirmCreate = true;
    const payload = serializeDraft(draft);
    assert.equal(payload.step, 3);
    assert.equal(payload.requirement, DUAL_PACK.defaultInstruction);
    assert.equal(payload.goal.xExtension.keep, true);
    assert.equal(payload.confirmCreate, false, "confirmation is never persisted");
    assert.equal(payload.questions, undefined);
    assert.equal(payload.warnings, undefined);
    assert.equal(payload.compilerCandidates, undefined);
    assert.equal(payload.compiler, undefined);
    assert.equal(/"questions"|"warnings"|"compilerCandidates"|"compiler"/.test(JSON.stringify(payload)), false);
    const saved = prefs.setDraft("actor:alice", "P9", payload);
    assert.equal(saved.ok, true);
    const loaded = prefs.getDraft("actor:alice", "P9");
    assert.ok(loaded);
    const restored = restoreDraft(loaded, { defaults: { nodeId: "N10" }, projectId: "P9", actor: "actor:alice" });
    assert.equal(restored.step, 3);
    assert.equal(restored.requirement, DUAL_PACK.defaultInstruction);
    assert.equal(restored.goal.allow[0].objectRef, "path:web/index.html");
    assert.equal(restored.goal.xExtension.keep, true);
    assert.equal(restored.goal.acceptanceRefs[0], "AC01");
    assert.equal(restored.scenarioPackId, "dual-approval");
    assert.equal(restored.clientTaskId, "ui-task-draft-0001");
    assert.equal(restored.execution.nodeId, "N10");
    assert.equal(restored.execution.harness, "claude");
    assert.equal(restored.execution.harnessExplicit, true);
    assert.equal(restored.execution.harnessSource, "explicit");
    assert.equal(restored.selectedNodeId, "N10");
    assert.equal(restored.customMakerChecker, true);
    // Old drafts without the explicit marker must not inherit harness/node.
    const legacyPayload = { ...payload, execution: { ...payload.execution } };
    delete legacyPayload.execution.harnessExplicit;
    delete legacyPayload.execution.harnessSource;
    const legacyRestored = restoreDraft(legacyPayload, { projectId: "P9" });
    assert.equal(legacyRestored.execution.harness, "");
    assert.equal(legacyRestored.execution.harnessExplicit, false);
    assert.equal(legacyRestored.execution.nodeId, "");
    assert.equal(legacyRestored.selectedNodeId, "");
    // A draft that pre-dates the marker but carried codex/node in JSON is also cleared.
    const codexPayload = {
      ...legacyPayload,
      execution: { ...legacyPayload.execution, harness: "codex", nodeId: "N10" },
      selectedNodeId: "N10",
    };
    const codexRestored = restoreDraft(codexPayload, { projectId: "P9" });
    assert.equal(codexRestored.execution.harness, "");
    assert.equal(codexRestored.execution.nodeId, "");
    assert.equal(codexRestored.selectedNodeId, "");
    assert.equal(restored.requiredApprovals, 3);
    assert.equal(restored.confirmCreate, false);
    assert.deepEqual(restored.requirements, [{ candidateId: "r-1", statement: "Keep API stable", conditions: [] }]);
    assert.deepEqual(restored.questions, []);
    assert.equal(restored.compiler.fallback, false);
    // Draft is scoped by actor and project.
    assert.equal(prefs.getDraft("actor:bob", "P9"), null);
    assert.equal(prefs.getDraft("actor:alice", "P10"), null);
    prefs.removePref("actor:alice", "P9", "draft");
    assert.equal(prefs.getDraft("actor:alice", "P9"), null);
  } finally {
    if (previous === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = previous;
  }
});

test("lossless JSON round-trip: unknown top/clause fields survive export and block create until removed", () => {
  const draft = validCustomDraft();
  draft.goal["x-extension"] = { note: "keep" };
  draft.goal.allow[0]["x-clause"] = "keepme";
  const exported = JSON.stringify(draft.goal, null, 2);
  const imported = JSON.parse(exported);
  draft.goal = imported;
  const pf1 = preflight(draft);
  assert.equal(pf1.ok, false);
  assert.deepEqual(
    pf1.errors.map((error) => error.code).sort(),
    ["UNKNOWN_CLAUSE_FIELD", "UNKNOWN_GOAL_FIELD"]
  );
  assert.equal(buildCreateRequest(draft).ok, false);
  assert.match(JSON.stringify(draft.goal), /x-extension/);
  assert.match(JSON.stringify(draft.goal), /x-clause/);
  delete draft.goal["x-extension"];
  delete draft.goal.allow[0]["x-clause"];
  assert.equal(preflight(draft).ok, true);
  assert.equal(buildCreateRequest(draft).ok, true);
  // Valid Goal can always be built as a compiler baseGoal.
  const base = compileBaseGoal(draft);
  assert.equal(base.ok, true);
  assert.equal("x-extension" in base.goal, false);
  draft.goal["x-extension"] = true;
  assert.deepEqual(compileBaseGoal(draft), { ok: false, reason: "unknown-goal-fields" });
});

test("summary and fix links are deterministic", () => {
  const draft = validCustomDraft({
    requirements: [{ candidateId: "r-1", statement: "Keep API stable" }],
    questions: [{ questionId: "q-1", question: "Clarify?", reason: "X", relatedCandidateIds: [] }],
  });
  draft.selectedNodeId = "N10";
  const summary = summarizeDraft(draft);
  assert.equal(summary.requirement, REQUIREMENT);
  assert.deepEqual(summary.allowed, ["path:web/index.html"]);
  assert.deepEqual(summary.denied, ["path:ac/store.py"]);
  assert.deepEqual(summary.requirements, ["Keep API stable"]);
  assert.deepEqual(summary.acceptanceRefs, ["AC01"]);
  assert.equal(summary.nodeId, "N10");
  assert.equal(summary.policy.source, "standard");
  assert.equal(summary.policy.makerChecker, false);
  assert.equal(summary.questionsCount, 1);
  const packDraft = draftFromScenarioPack(DUAL_PACK);
  const packSummary = summarizeDraft(packDraft, { scenarioPack: DUAL_PACK });
  assert.equal(packSummary.policy.source, "scenario");
  assert.equal(packSummary.policy.requiredApprovals, 2);
  assert.equal(packSummary.policy.makerChecker, true);
  assert.equal(summaryFor(scenarioPolicy(READONLY_PACK)).requiredApprovals, 1);
  assert.deepEqual(inferAcceptanceRefs("AC01 and AC02 plus AC01"), ["AC01", "AC02"]);
  assert.deepEqual(inferAcceptanceRefs("no refs"), []);
});

function summaryFor(policy) {
  return { requiredApprovals: policy.requiredApprovals };
}

test("explicit harness: empty harness blocks create; session choice needs explicit marker", () => {
  const base = validCustomDraft();
  assert.equal(buildCreateRequest(base).body.harness, "codex");
  const noHarness = validCustomDraft({
    execution: { ...validCustomDraft().execution, harness: "", harnessExplicit: false, harnessSource: "" },
  });
  const blocked = buildCreateRequest(noHarness);
  assert.equal(blocked.ok, false);
  assert.ok(blocked.errors.some((e) => e.code === "HARNESS_REQUIRED" && e.fix && e.fix.step === 3 && e.fix.target === "harness"));
  // Explicitly selected session value serializes/restores with the marker.
  const picked = createEmptyDraft({ projectId: "P9", clientTaskId: "ui-task-test-0002" });
  picked.requirement = REQUIREMENT;
  picked.goal = cloneJson(validCustomDraft().goal);
  picked.execution = { ...picked.execution, harness: "claude", harnessExplicit: true, harnessSource: "explicit", nodeId: "N11" };
  picked.selectedNodeId = "N11";
  const round = restoreDraft(serializeDraft(picked), { projectId: "P9" });
  assert.equal(round.execution.harness, "claude");
  assert.equal(round.execution.harnessExplicit, true);
  assert.equal(round.execution.nodeId, "N11");
  assert.equal(round.selectedNodeId, "N11");
  // Restored drafts require recompile; clear that independent gate to assert
  // the explicit harness is carried into the create body.
  round.needsRecompile = false;
  round.compiler = { ...round.compiler, ok: true, source: "compiler", unverified: false };
  round.compiledRequirement = round.requirement;
  assert.equal(buildCreateRequest(round).body.harness, "claude");
  // An explicit custom value is preserved too (never silently rewritten to codex).
  const custom = validCustomDraft({ execution: { ...validCustomDraft().execution, harness: "local-runner" } });
  assert.equal(buildCreateRequest(custom).body.harness, "local-runner");
  // Empty harness on a restored draft cannot be auto-filled by defaults.
  const restoredEmpty = restoreDraft(serializeDraft({ ...picked, execution: { ...picked.execution, harness: "", harnessExplicit: true } }), {
    projectId: "P9",
    defaults: { harness: "codex", nodeId: "N10" },
  });
  assert.equal(restoredEmpty.execution.harness, "");
  assert.equal(restoredEmpty.execution.harnessExplicit, false);
  assert.equal(restoredEmpty.execution.nodeId, "");
  assert.ok(buildCreateRequest(restoredEmpty).errors.some((e) => e.code === "HARNESS_REQUIRED"));
});

test("preflight: read-only pack has no allow scope expansion and accepts deny-only goals", () => {
  const draft = draftFromScenarioPack(READONLY_PACK);
  assert.equal(preflight(draft, { scenarioPack: READONLY_PACK }).ok, true);
  assert.ok(draft.goal.deny.some((clause) => clause.objectRef === "datastore:business-rows"));
  assert.equal(draft.goal.allow.length, 0);
  const expanded = cloneJson(draft);
  expanded.goal.allow.push({
    clauseId: "C-ALLOW-1",
    sourceRef: "requirement#chars:0-0",
    subject: "DEVELOPMENT",
    polarity: "ALLOW",
    objectRef: "path:web/index.html",
    action: "write",
    phase: "IMPLEMENT",
    conditions: [],
    exceptions: [],
  });
  const errs = preflight(expanded, { scenarioPack: READONLY_PACK }).errors;
  assert.ok(errs.some((e) => e.code === "OUT_OF_SCOPE_PATH"));
  assert.equal(errs.some((e) => e.code === "ALLOW_DENY_CONFLICT"), false);
});

test("multiline requirement: newlines/tabs allowed, CRLF normalized, other C0 rejected", () => {
  const multiline = "Update the login page in web/index.html.\n\nDo not modify ac/store.py.\n\tVerify with AC01.\r\nKeep tests green.";
  const normalized = normalizeMultilineText(multiline);
  assert.equal(normalized.includes("\r"), false);
  assert.equal(normalized.includes("\n\n"), true);
  assert.equal(normalized.includes("\t"), true);
  const draft = validCustomDraft({
    requirement: multiline,
    goal: { ...validCustomDraft().goal, instructionRef: multiline },
  });
  const pf = preflight(draft);
  assert.equal(pf.ok, true, JSON.stringify(pf.errors));
  const req = buildCreateRequest(draft);
  assert.equal(req.ok, true);
  assert.equal(req.body.goal.instructionRef, multiline);
  assert.match(req.body.goal.instructionRef, /\n\tVerify/);
  assert.equal(summarizeDraft(draft).requirement, multiline);
  // Only C0 controls other than tab/LF/CR are rejected; the error code is
  // distinct from the empty-requirement error.
  for (const bad of ["bad\u0000text", "bad\u0007bell", "bad\u001b[31m"]) {
    const badDraft = validCustomDraft({
      requirement: bad,
      goal: { ...validCustomDraft().goal, instructionRef: bad },
    });
    const errors = preflight(badDraft).errors;
    assert.ok(errors.some((error) => error.code === "REQUIREMENT_CONTROL_CHARS"), bad);
    assert.ok(errors.some((error) => error.code === "INSTRUCTION_CONTROL_CHARS"), bad);
    assert.equal(errors.some((error) => error.code === "REQUIREMENT_REQUIRED"), false);
  }
  // Multiline fallback keeps the full text and inferred refs.
  const fb = fallbackDraft(draft, { error: "timeout", requirement: multiline });
  assert.equal(fb.requirement, multiline);
  assert.equal(fb.goal.instructionRef, multiline);
  assert.deepEqual(fb.goal.acceptanceRefs, ["AC01"]);
  assert.equal(preflight(fb).errors.some((e) => e.code === "RECOMPILE_REQUIRED"), false);
});

test("restored draft is unverified and requires recompile before create", () => {
  const original = validCustomDraft({
    step: 3,
    goal: { ...validCustomDraft().goal, evidenceRefs: ["EV-1"] },
  });
  original.requirements = [{ candidateId: "req-manual-1", statement: "Keep API stable", conditions: [] }];
  const payload = serializeDraft(original);
  const restored = restoreDraft(payload, { projectId: "P9" });
  assert.equal(restored.execution.harness, "codex");
  assert.equal(restored.execution.harnessExplicit, true);
  assert.equal(restored.execution.nodeId, "N10");
  assert.equal(restored.needsRecompile, true);
  assert.equal(restored.compiler.ok, false);
  assert.equal(restored.compiler.source, "restored");
  assert.equal(restored.compiler.unverified, true);
  assert.equal(restored.compiledRequirement, "");
  assert.deepEqual(restored.questions, []);
  assert.deepEqual(restored.warnings, []);
  assert.deepEqual(restored.goal.evidenceRefs, ["EV-1"]);
  // Unknown extension fields are preserved but block the strict contract until
  // removed; the recompile gate is independent and stacks with it.
  delete restored.goal.evidenceRefs;
  const blocked = preflight(restored);
  assert.equal(blocked.ok, false);
  const gate = blocked.errors.find((error) => error.code === "RECOMPILE_REQUIRED");
  assert.ok(gate, "restored draft must be blocked until recompiled");
  assert.deepEqual(gate.fix, { step: 2, target: "recompile" });
  assert.equal(buildCreateRequest(restored).ok, false);
  // After a compile/fallback attempt the gate clears and creation proceeds.
  restored.needsRecompile = false;
  restored.compiler = { ...restored.compiler, ok: true, source: "compiler", unverified: false };
  restored.compiledRequirement = restored.requirement;
  assert.equal(preflight(restored).ok, true);
  assert.equal(buildCreateRequest(restored).ok, true);
  // Restored fallback drafts are also unverified; any compile attempt clears
  // the gate, and fallbackDraft itself never claims a successful compile.
  const fallbackSource = validCustomDraft({ fallback: true, needsRecompile: true });
  fallbackSource.compiler = { ...fallbackSource.compiler, attempted: true, ok: false, source: "fallback", fallback: true };
  const restoredFallback = restoreDraft(serializeDraft(fallbackSource), { projectId: "P9" });
  assert.equal(restoredFallback.needsRecompile, true);
  assert.equal(restoredFallback.fallback, true);
  assert.equal(restoredFallback.compiler.ok, false);
  assert.ok(preflight(restoredFallback).errors.some((e) => e.code === "RECOMPILE_REQUIRED"));
  const retried = fallbackDraft(restoredFallback, { error: "still offline", requirement: restoredFallback.requirement });
  assert.equal(retried.needsRecompile, false);
  assert.equal(retried.compiler.ok, false);
  assert.equal(retried.compiler.source, "fallback");
  assert.equal(preflight(retried).errors.some((e) => e.code === "RECOMPILE_REQUIRED"), false);
});

test("recompile preserves manual must-satisfy guidance but refreshes compiler clauses", () => {
  const compiled = [
    { candidateId: "cand-1", statement: "Compiler requirement", conditions: [] },
    { candidateId: "req-manual-1", statement: "Duplicate manual", conditions: [] },
  ];
  const previous = [
    { candidateId: "req-manual-1", statement: "Manual one", conditions: ["keep"] },
    { candidateId: "req-manual-2", statement: "Manual two", conditions: [] },
    { candidateId: "cand-old", statement: "Old compiler candidate", conditions: [] },
  ];
  const merged = mergeManualRequirements(compiled, previous);
  assert.deepEqual(
    merged.map((item) => item.candidateId),
    ["cand-1", "req-manual-1", "req-manual-2"]
  );
  assert.equal(merged[1].statement, "Duplicate manual");
  assert.deepEqual(merged[2], { candidateId: "req-manual-2", statement: "Manual two", conditions: [] });
  assert.equal(merged.some((item) => item.candidateId === "cand-old"), false);
  assert.deepEqual(mergeManualRequirements(null, null), []);
  assert.deepEqual(mergeManualRequirements([], previous).map((x) => x.candidateId), ["req-manual-1", "req-manual-2"]);
});

test("scenario recompile filters out-of-scope compiler clauses and preserves template scope", () => {
  const draft = draftFromScenarioPack(DUAL_PACK);
  // Simulate a compiler recompile result: the pack's template clauses plus an
  // extra generic ALLOW inferred from "前端页面" (outside dual-approval scope).
  const mapped = {
    instructionRef: draft.requirement,
    allow: [
      cloneJson(draft.goal.allow[0]),
      {
        clauseId: "cand-1",
        sourceRef: "requirement#chars:3-7",
        subject: "DEVELOPMENT",
        polarity: "ALLOW",
        objectRef: "path:frontend",
        action: "write",
        phase: "IMPLEMENT",
        conditions: ["explicit allow"],
        exceptions: [],
      },
    ],
    deny: [cloneJson(draft.goal.deny[0])],
    acceptanceRefs: ["AC01"],
    sourceRefs: [{ ref: "requirement", locator: "chars:0-50" }],
  };
  const scoped = scopeGoalToScenario(mapped, DUAL_PACK, {
    previousGoal: draft.goal,
    requirement: draft.requirement,
  });
  assert.deepEqual(
    scoped.goal.allow.map((clause) => clause.objectRef),
    ["path:web/index.html"]
  );
  assert.deepEqual(
    scoped.goal.deny.map((clause) => clause.objectRef),
    ["path:ac/store.py"]
  );
  assert.deepEqual(scoped.dropped, [
    { side: "allow", objectRef: "path:frontend", reason: "out-of-scope" },
  ]);
  assert.equal(scoped.goal.allow[0].clauseId, "C-ALLOW-1");
  assert.deepEqual(scoped.goal.acceptanceRefs, ["AC01"]);
  assert.deepEqual(scoped.goal.sourceRefs, [
    { ref: "scenario:dual-approval@1.0.0", locator: "goalTemplate" },
    { ref: "requirement", locator: "chars:0-50" },
  ]);
  const candidate = validCustomDraft({
    scenarioPackId: "dual-approval",
    scenarioPackVersion: "1.0.0",
    requirement: draft.requirement,
    goal: scoped.goal,
    execution: { ...validCustomDraft().execution },
  });
  candidate.selectedNodeId = "N10";
  const pf = preflight(candidate, { scenarioPack: DUAL_PACK });
  assert.equal(pf.ok, true, JSON.stringify(pf.errors));
  // User edits to the in-scope template clause survive the recompile.
  const edited = cloneJson(draft);
  edited.goal.allow[0].conditions = ["only inside the isolated workspace", "keep tests green"];
  const scopedEdit = scopeGoalToScenario(mapped, DUAL_PACK, {
    previousGoal: edited.goal,
    requirement: edited.requirement,
  });
  assert.deepEqual(scopedEdit.goal.allow[0].conditions, [
    "only inside the isolated workspace",
    "keep tests green",
  ]);
  // A compiler deny that conflicts with a template allow is dropped; an
  // out-of-scope manual allow is dropped; an in-scope manual allow survives.
  const twoAllowPack = {
    ...DUAL_PACK,
    goalTemplate: {
      ...DUAL_PACK.goalTemplate,
      allow: [
        ...DUAL_PACK.goalTemplate.allow,
        {
          clauseId: "C-ALLOW-2",
          sourceRef: "scenario:dual-approval@1.0.0#goalTemplate",
          subject: "DEVELOPMENT",
          polarity: "ALLOW",
          objectRef: "path:web/other.html",
          action: "write",
          phase: "IMPLEMENT",
          conditions: [],
          exceptions: [],
        },
      ],
    },
  };
  const manual = cloneJson(draft);
  manual.goal.allow.push({
    clauseId: "C-ALLOW-MANUAL",
    sourceRef: "requirement#chars:0-0",
    subject: "DEVELOPMENT",
    polarity: "ALLOW",
    objectRef: "path:web/other.html",
    action: "write",
    phase: "IMPLEMENT",
    conditions: [],
    exceptions: [],
  });
  manual.goal.allow.push({
    clauseId: "C-ALLOW-BAD",
    sourceRef: "requirement#chars:0-0",
    subject: "DEVELOPMENT",
    polarity: "ALLOW",
    objectRef: "path:src/escape.js",
    action: "write",
    phase: "IMPLEMENT",
    conditions: [],
    exceptions: [],
  });
  const conflictingMapped = {
    ...mapped,
    allow: [
      ...mapped.allow,
      {
        ...cloneJson(draft.goal.deny[0]),
        clauseId: "cand-9",
        polarity: "ALLOW",
        objectRef: "path:web/other.html",
      },
    ],
    deny: [
      ...mapped.deny,
      {
        ...cloneJson(draft.goal.allow[0]),
        clauseId: "cand-10",
        polarity: "DENY",
        objectRef: "path:web/index.html",
      },
    ],
  };
  const scopedTwo = scopeGoalToScenario(conflictingMapped, twoAllowPack, {
    previousGoal: manual.goal,
    requirement: manual.requirement,
  });
  assert.deepEqual(
    scopedTwo.goal.allow.map((clause) => clause.objectRef).sort(),
    ["path:web/index.html", "path:web/other.html"]
  );
  assert.equal(
    scopedTwo.goal.allow.some((clause) => clause.objectRef === "path:src/escape.js"),
    false
  );
  assert.equal(
    scopedTwo.goal.deny.some((clause) => clause.objectRef === "path:web/index.html"),
    false
  );
  assert.ok(scopedTwo.dropped.some((item) => item.objectRef === "path:src/escape.js"));
  assert.ok(scopedTwo.dropped.some((item) => item.objectRef === "path:web/index.html" && item.side === "deny"));
  // read-only-query has no allow scope: a compiler ALLOW is dropped and the
  // template's deny-only goal remains valid.
  const readOnly = draftFromScenarioPack(READONLY_PACK);
  const readOnlyScoped = scopeGoalToScenario(
    {
      ...readOnly.goal,
      allow: [
        {
          clauseId: "cand-allow",
          sourceRef: "requirement#chars:0-0",
          subject: "DEVELOPMENT",
          polarity: "ALLOW",
          objectRef: "path:web/index.html",
          action: "write",
          phase: "IMPLEMENT",
          conditions: [],
          exceptions: [],
        },
      ],
    },
    READONLY_PACK,
    { previousGoal: readOnly.goal, requirement: readOnly.requirement }
  );
  assert.deepEqual(readOnlyScoped.goal.allow, []);
  assert.equal(readOnlyScoped.goal.deny[0].objectRef, "datastore:business-rows");
  assert.equal(
    preflight({ ...readOnly, goal: readOnlyScoped.goal }, { scenarioPack: READONLY_PACK }).ok,
    true
  );
});

const DELIVERY_PROFILES_CONTRACT = JSON.parse(
  readFileSync(
    new URL("../../../contracts/delivery_profiles/v1.json", import.meta.url),
    "utf8"
  )
);

test("delivery profiles: shared catalog drives analysis path, sections, citations and sourceRef", () => {
  const normalized = normalizeDeliveryProfiles(DELIVERY_PROFILES_CONTRACT);
  assert.equal(normalized.ok, true, normalized.error);
  assert.deepEqual(Object.keys(normalized.profiles).sort(), ["analysis", "code"]);
  const profile = normalized.profiles.analysis;
  assert.equal(profile.id, "analysis-doc");
  assert.equal(profile.version, "1");
  assert.equal(profile.source, "profile");
  assert.equal(profile.defaultOutputPath, "docs/analysis.md");
  assert.deepEqual(profile.requiredSections, [
    "结论|Conclusion",
    "目标|Scope",
    "设计|Design",
    "测试|Test",
    "历史|History",
    "风险|Risk",
    "参考|Reference",
  ]);
  assert.equal(profile.citationPolicy.mode, "required");
  assert.equal(deliveryProfileSourceRef(profile), "delivery-profile:analysis-doc@v1");

  const en = renderDeliveryDirective(profile, { path: "docs/analysis.md", locale: "en" });
  assert.match(en, /Write the full analysis to Markdown at docs\/analysis\.md/);
  assert.match(en, /结论\/Conclusion, 目标\/Scope, 设计\/Design, 测试\/Test/);
  assert.match(en, /Cite every provided reference material ID and do not invent IDs\.$/);
  const zh = renderDeliveryDirective(profile, { path: "docs/analysis.md", locale: "zh" });
  assert.match(zh, /请把完整分析写入 docs\/analysis\.md 这个 Markdown 文件/);
  assert.match(zh, /结论\/Conclusion、目标\/Scope、设计\/Design、测试\/Test/);
  assert.match(zh, /。请引用本次提供的每个 material id，不要编造未提供的 id。$/);
  const customPath = renderDeliveryDirective(profile, { path: "reports/design.md", locale: "en" });
  assert.match(customPath, /reports\/design\.md/);

  for (const path of ["docs/analysis.md", "reports/design.md", "docs/a.MD", "./docs/analysis.md"]) {
    assert.ok(isValidDeliveryOutputPath(path, profile), path);
  }
  assert.equal(isValidDeliveryOutputPath("./docs/analysis.md", profile), "docs/analysis.md");
  for (const bad of [
    "",
    "/docs/analysis.md",
    "analysis.md",
    "../analysis.md",
    "docs/../analysis.md",
    "docs//analysis.md",
    "docs/analysis.txt",
    "docs\\analysis.md",
    "C:/docs/analysis.md",
    "docs/analysis.md\u0000",
  ]) {
    assert.equal(isValidDeliveryOutputPath(bad, profile), "", JSON.stringify(bad));
  }

  assert.deepEqual(deliveryMaterialPolicy(profile), {
    attachResolvedMaterials: true,
    maxMaterials: 8,
    promptBudgetChars: 7400,
    instructionMaxChars: 8000,
    excerptMaxChars: 500,
    appendixLimitChars: 7400,
  });
  assert.equal(deliveryMaterialPolicy(normalized.profiles.code).maxMaterials, 8);
});

test("delivery profiles: profile data overrides template, path and section wording", () => {
  const custom = JSON.parse(JSON.stringify(DELIVERY_PROFILES_CONTRACT));
  const analysis = custom.profiles.find((item) => item.deliveryType === "analysis");
  analysis.defaultOutputPath = "reports/design.md";
  analysis.allowedWriteScopes = ["reports/"];
  analysis.requiredSections = ["风险|Risk"];
  analysis.instructionTemplate = {
    en: "Write {sections} to {path}.",
    zh: "写入 {path}，覆盖 {sections}。",
  };
  analysis.citationPolicy = {
    mode: "required",
    materialIdPattern: "material:[0-9a-f]{16}",
    instruction: { en: "Cite materials.", zh: "引用材料。" },
  };
  const normalized = normalizeDeliveryProfiles(custom);
  assert.equal(normalized.ok, true, normalized.error);
  const profile = normalized.profiles.analysis;
  assert.equal(profile.defaultOutputPath, "reports/design.md");
  assert.equal(profile.allowedWriteScopes[0], "reports/");
  assert.equal(
    renderDeliveryDirective(profile, { path: "reports/design.md", locale: "en" }),
    "Write 风险/Risk to reports/design.md. Cite materials."
  );
  assert.equal(
    renderDeliveryDirective(profile, { path: "reports/design.md", locale: "zh" }),
    "写入 reports/design.md，覆盖 风险/Risk。引用材料。"
  );
});

test("delivery profiles: invalid payload or missing profile falls back safely", () => {
  assert.equal(normalizeDeliveryProfiles(null).ok, false);
  assert.equal(normalizeDeliveryProfiles({ schemaVersion: "1", profiles: [] }).ok, false);
  assert.equal(normalizeDeliveryProfiles({ schemaVersion: "2", profiles: [] }).ok, false);
  const tampered = JSON.parse(JSON.stringify(DELIVERY_PROFILES_CONTRACT));
  const analysis = tampered.profiles.find((item) => item.deliveryType === "analysis");
  analysis.defaultOutputPath = "../outside.md";
  analysis.outputPattern = ".*";
  assert.equal(normalizeDeliveryProfiles(tampered).ok, false);
  const noSections = JSON.parse(JSON.stringify(DELIVERY_PROFILES_CONTRACT));
  const noSectionsAnalysis = noSections.profiles.find((item) => item.deliveryType === "analysis");
  noSectionsAnalysis.instructionTemplate = { en: "Write {path}.", zh: "写入 {path}。" };
  assert.equal(normalizeDeliveryProfiles(noSections).ok, false);
  const unanchored = JSON.parse(JSON.stringify(DELIVERY_PROFILES_CONTRACT));
  unanchored.profiles.find((item) => item.deliveryType === "analysis").outputPattern = "docs/.*";
  assert.equal(normalizeDeliveryProfiles(unanchored).ok, false);
  const badRegex = JSON.parse(JSON.stringify(DELIVERY_PROFILES_CONTRACT));
  badRegex.profiles.find((item) => item.deliveryType === "analysis").outputPattern = "^([$";
  assert.equal(normalizeDeliveryProfiles(badRegex).ok, false);

  const fallback = deliveryProfileFor({}, "analysis");
  assert.equal(fallback.source, "fallback");
  assert.equal(fallback.defaultOutputPath, "docs/analysis.md");
  assert.equal(deliveryProfileSourceRef(fallback), "delivery-profile:analysis-doc@v1");
  assert.equal(isValidDeliveryOutputPath("docs/analysis.md", fallback), "docs/analysis.md");
  assert.equal(isValidDeliveryOutputPath("../outside.md", fallback), "");
  assert.equal(
    renderDeliveryDirective(fallback, {
      path: "docs/analysis.md",
      locale: "en",
      fallbackText: "fixed i18n directive",
    }),
    "fixed i18n directive"
  );
  assert.deepEqual(deliveryMaterialPolicy(fallback), {
    attachResolvedMaterials: true,
    maxMaterials: 8,
    promptBudgetChars: 7400,
    instructionMaxChars: 8000,
    excerptMaxChars: 500,
    appendixLimitChars: 7400,
  });
  const codeFallback = deliveryProfileFor({}, "code");
  assert.equal(codeFallback.source, "fallback");
  assert.equal(deliveryProfileSourceRef(codeFallback), "delivery-profile:code@v1");
});

function makeSimpleModeHarness({ api, draft = null } = {}) {
  const target = draft || {
    requirement: "",
    goal: {
      instructionRef: "",
      allow: [],
      deny: [],
      acceptanceRefs: [],
      sourceRefs: [],
    },
  };
  const ui = {
    T: (key, params = {}) =>
      key === "wizardSimpleAnalysisDirective"
        ? `FALLBACK DIRECTIVE ${params.path || ""}`.trim()
        : key,
    render: () => {},
    bridge: { api },
    destroyed: false,
    root: null,
    stepError: "",
  };
  const nodes = {
    harnessSelected: () => true,
    loadNodes: async () => {},
    nodeSelectionReady: () => true,
    nodesState: { status: "ok", items: [] },
  };
  const simple = createSimpleMode({
    ui,
    store: { draft: target },
    nodes,
    fields: { focusElement: () => {}, agentAssumptionsBlock: () => null },
    checks: {
      markChanged: () => {},
      rebuildPreflight: () => {},
      preflightResult: { ok: true },
    },
    compiler: { cancelCompilation: () => {} },
    createState: { error: null, submitting: false },
    submitCreate: async () => {},
    readAgentDraft: () => ({ inFlight: false, error: "", message: "", harness: "" }),
  });
  return { simple, draft: target, nodes };
}

test("simple mode: loaded profile drives applyDelivery without legacy magic sourceRef", async () => {
  let requested = "";
  const { simple, draft } = makeSimpleModeHarness({
    api: async (path) => {
      requested = path;
      return DELIVERY_PROFILES_CONTRACT;
    },
  });
  const state = await simple.loadDeliveryProfiles();
  assert.equal(requested, "/v1/delivery-profiles");
  assert.equal(state.status, "ready");
  assert.equal(draft.requirement, "");
  simple.setDelivery("analysis");
  assert.equal(simple.simpleDelivery, "analysis");
  assert.equal(simple.validateDelivery().ok, true);
  simple.applyDelivery("Analyze the refund flow.");
  assert.equal(draft.goal.allow.length, 1);
  assert.equal(draft.goal.allow[0].sourceRef, "delivery-profile:analysis-doc@v1");
  assert.equal(draft.goal.allow[0].objectRef, "path:docs/analysis.md");
  assert.match(draft.requirement, /Analyze the refund flow\./);
  assert.match(draft.requirement, /Write the full analysis to Markdown at docs\/analysis\.md/);
  assert.match(draft.requirement, /结论\/Conclusion, 目标\/Scope, 设计\/Design, 测试\/Test/);
  assert.match(draft.requirement, /Cite every provided reference material ID/);
  assert.equal(draft.goal.sourceRefs.length, 1);
  assert.equal(draft.goal.sourceRefs[0].ref, "delivery-profile:analysis-doc@v1");
  assert.equal(draft.goal.sourceRefs[0].locator, "analysis");
  assert.deepEqual(simple.simpleExecutionMeta(), { deliveryType: "analysis" });
  assert.equal(JSON.stringify(draft).includes("#analysis-doc-profile"), false);
  // A custom output path is validated by the profile pattern and written into
  // both the ALLOW clause and the rendered directive.
  simple.updateAnalysisPath("reports/design.md");
  assert.equal(simple.validateDelivery().ok, true);
  simple.applyDelivery("Analyze the refund flow.");
  assert.equal(draft.goal.allow[0].objectRef, "path:reports/design.md");
  assert.match(draft.requirement, /reports\/design\.md/);
  simple.updateAnalysisPath("../escape.md");
  const invalid = simple.validateDelivery();
  assert.equal(invalid.ok, false);
  assert.equal(invalid.message, "wizardSimpleAnalysisPathInvalid");
});

test("general workspace: code and analysis checks stay available by delivery", () => {
  const code = {
    acceptanceId: "CODEUNIT", assertionCount: 3, assertionIds: ["CODEUNIT", "CODEUNIT-TESTS", "CODEUNIT-PROTECTED"],
    paths: ["src/", "tests/"],
    targets: [
      { kind: "path_scope", paths: ["src/"] },
      { kind: "tests_preserve", paths: ["src/"] },
      { kind: "no_path_changes", paths: ["tests/"] },
    ],
  };
  const checks = [
    { acceptanceId: "AGENTWORK", assertionCount: 1, targets: [{ kind: "workspace_rev", paths: [] }], paths: [] },
    {
      acceptanceId: "ANALYSISDOC", assertionCount: 4, paths: ["docs/analysis.md"],
      targets: [
        { kind: "file_exists", paths: ["docs/analysis.md"] },
        { kind: "path_scope", paths: ["docs/analysis.md"] },
        { kind: "material_citations", paths: ["docs/analysis.md"] },
        { kind: "markdown_sections", paths: ["docs/analysis.md"] },
      ],
    },
  ];
  const node = { online: true, availableActions: ["read", "write"], acceptanceChecks: checks };
  assert.deepEqual(
    deliveryAcceptanceCatalog(checks, "analysis").map((item) => item.acceptanceId),
    ["ANALYSISDOC"],
  );
  assert.deepEqual(
    deliveryAcceptanceCatalog(checks, "code").map((item) => item.acceptanceId),
    ["AGENTWORK"],
  );
  assert.deepEqual(
    deliveryAcceptanceCatalog(checks, "code", "agent").map((item) => item.acceptanceId),
    ["AGENTWORK"],
  );
  assert.equal(hasCodeStarter([node]), false);
  assert.equal(hasDocumentStarter([node]), false);
  const mixed = [code, ...checks];
  const mixedNode = { ...node, acceptanceChecks: mixed };
  assert.equal(hasCodeStarter([mixedNode]), true);
  assert.equal(hasGeneralCode([mixedNode]), true);
  assert.equal(hasAnalysisChecks([mixedNode]), true);
  assert.equal(hasDocumentStarter([mixedNode]), false);
  assert.deepEqual(
    deliveryAcceptanceCatalog(mixed, "code", "tests").map((item) => item.acceptanceId),
    ["CODEUNIT"],
  );
  assert.deepEqual(
    deliveryAcceptanceCatalog(mixed, "code", "agent").map((item) => item.acceptanceId),
    ["AGENTWORK"],
  );
  assert.deepEqual(
    deliveryAcceptanceCatalog(mixed, "analysis").map((item) => item.acceptanceId),
    ["ANALYSISDOC"],
  );
});

test("simple mode: profile load failure falls back to the fixed i18n directive", async () => {
  const { simple, draft } = makeSimpleModeHarness({
    api: async () => {
      throw new Error("HTTP 503 (DELIVERY_PROFILES_UNAVAILABLE)");
    },
  });
  const state = await simple.loadDeliveryProfiles();
  assert.equal(state.status, "fallback");
  simple.setDelivery("analysis");
  assert.equal(simple.validateDelivery().ok, true);
  simple.applyDelivery("Analyze the refund flow.");
  assert.equal(draft.goal.allow[0].sourceRef, "delivery-profile:analysis-doc@v1");
  assert.equal(draft.goal.allow[0].objectRef, "path:docs/analysis.md");
  assert.match(draft.requirement, /FALLBACK DIRECTIVE docs\/analysis\.md/);
  assert.match(draft.requirement, /Analyze the refund flow\./);
  assert.equal(JSON.stringify(draft).includes("#analysis-doc-profile"), false);
  // Fallback path validation still rejects traversal and absolute paths.
  simple.updateAnalysisPath("/etc/passwd.md");
  assert.equal(simple.validateDelivery().ok, false);
  simple.updateAnalysisPath("docs/analysis.md");
  assert.equal(simple.validateDelivery().ok, true);
});

const codeCheck = {
  acceptanceId: "CODEUNIT", assertionCount: 3, summary: "Check scope and protect passing tests",
  paths: ["src/", "tests/"],
  targets: [
    { kind: "path_scope", paths: ["src/"] },
    { kind: "tests_preserve", paths: ["src/"] },
    { kind: "no_path_changes", paths: ["tests/"] },
  ],
};
const codeNode = {
  nodeId: "local", online: true, environment: { harness: "opencode" },
  availableActions: ["read", "write"], acceptanceChecks: [codeCheck],
  workspace: { allowedModes: ["isolated_copy"] },
};

function moduleNode(source = "app/lib/", tests = "app/spec/") {
  return { ...codeNode, acceptanceChecks: [{
    ...codeCheck, assertionCount: 3, paths: [tests, source],
    targets: [
      { kind: "no_path_changes", paths: [tests] },
      { kind: "tests_preserve", paths: [source] },
      { kind: "path_scope", paths: [source] },
    ],
  }] };
}

test("code plan: custom scopes require one exact catalog shared across workers", () => {
  const node = moduleNode();
  const reversed = moduleNode();
  reversed.acceptanceChecks[0].targets.reverse();
  reversed.acceptanceChecks[0].paths.reverse();
  assert.ok(hasCodeStarter([node, reversed]));
  assert.ok(hasCodeStarter([moduleNode("x".repeat(119) + "/", "APP_2/qa-v1.0/")]));
  for (const root of ["", "app", "/app/", "../app/", "app/./", "app//", ".hidden/", "a/-b/",
    "模块/", "path:root/", "a*b/", "a b/", "x".repeat(120) + "/", "a/\n"]) {
    assert.equal(hasCodeStarter([moduleNode(root, "spec/")]), false, root);
    assert.equal(hasCodeStarter([moduleNode("lib/", root)]), false, root);
  }
  for (const other of [codeNode, moduleNode("app/lib/", "test/"), moduleNode("other/", "app/spec/")]) {
    assert.equal(hasCodeStarter([node, other]), false);
  }
  assert.ok(hasCodeStarter([moduleNode("src/", "tests/"), codeNode]));
  assert.equal(hasCodeStarter([node, { online: false, acceptanceCapabilities: { mode: "OPTIONAL" } }]), false);
  for (const tests of ["app/", "app/lib/", "app/lib/spec/", "App/Lib/spec/", "APP/"]) {
    assert.equal(hasCodeStarter([moduleNode("app/lib/", tests)]), false);
  }
  const [check] = node.acceptanceChecks;
  const [protect, preserve, scope] = check.targets;
  for (const patch of [
    { assertionCount: "3" }, { assertionCount: 2 }, { paths: ["app/lib/"] },
    { paths: ["app/lib/", "app/spec/", "app/spec/"] }, { paths: ["app/lib/", "tests/"] },
    { targets: [null, preserve, scope] }, { targets: [protect, preserve, preserve] },
    { targets: [{ ...protect, paths: check.paths }, preserve, scope] },
    { targets: [protect, { ...preserve, paths: protect.paths }, scope] },
    { targets: [protect, preserve, { ...scope, paths: "app/lib/" }] },
    { targets: [preserve, scope], assertionCount: 2, paths: ["app/lib/"] },
  ]) assert.equal(hasCodeStarter([{ ...node, acceptanceChecks: [{ ...check, ...patch }] }]), false);
});

test("code plan: suggest one literal source file only inside the advertised default", () => {
  const root = "packages/v1.2/lib/";
  for (const ext of ["tsx", "ts", "jsx", "go", "java", "kt", "rs", "swift", "rb", "cs", "php", "cpp", "vue"]) {
    const file = root + "main/Counter." + ext;
    assert.equal(suggestedCodeFile("Edit " + file + ".", root, root), file);
    assert.equal(suggestedCodeFile("Edit " + file, root + "main/", root), "");
    assert.equal(validCodePath(file, root), true);
  }
  for (const path of ["src/a.py", "packages/v1x2/lib/a.py", root + "../a.py", root + "a.ts or " + root + "b.ts",
    "/" + root + "main.ts", root + "a.ts#x", "https://example.org/" + root + "a.ts"]) {
    assert.equal(suggestedCodeFile(path, root, root), "", path);
  }
});

test("code plan: require the exact Host checks, never infer tests from paths, names or summaries", () => {
  const readOnly = { online: true, availableActions: ["read"] };
  assert.equal(hasCodeStarter([codeNode, readOnly, { online: false }]), true);
  assert.equal(hasCodeStarter([readOnly]), false);
  assert.equal(hasCodeStarter([{ ...codeNode, online: false }]), false);
  for (const mode of ["OPTIONAL", "REQUIRED"]) {
    assert.equal(hasCodeStarter([{ ...codeNode, acceptanceCapabilities: { mode } }]), false);
  }
  for (const acceptanceChecks of [
    [], [codeCheck, codeCheck], [{ ...codeCheck, acceptanceId: "CODE" }],
    [{ ...codeCheck, assertionCount: 2 }], [{ ...codeCheck, paths: ["src/"] }],
    [{ ...codeCheck, targets: undefined }], [{ ...codeCheck, targets: Array(2).fill(codeCheck.targets[0]) }],
    [{ ...codeCheck, targets: [codeCheck.targets[0], { kind: "tests_preserve", paths: ["tests/"] }] }],
  ]) assert.equal(hasCodeStarter([codeNode, { ...codeNode, acceptanceChecks }]), false);
  for (const file of ["src/main.py", "src/目录/逻辑.py", "src/app/index.mjs", "src/main.test.js"]) {
    assert.equal(suggestedCodeFile("请修改 " + file + "。", "src/"), file);
    assert.equal(suggestedCodeFile("Fix " + file + ".", "src/other/"), "");
  }
  for (const request of ["src/a.py or src/b.py", "/src/a.py", "src/../secrets.py", "src/*.py",
    "src/c.py#test", "src/a.py.txt", "src/app/", "https://host/src/file.js", "src/ a.py"]) {
    assert.equal(suggestedCodeFile(request, "src/"), "", request);
  }
  for (const path of ["src/", "src/目录/", "src/example.py"]) assert.equal(validCodePath(path), true, path);
  for (const path of ["", "src", "src2/", "tests/a", "/src/", "./src/", "src/./x", "src/../tests",
    "src//", "src//x", "src/*", "src/#x", "src/a\\b", "src/a\nb", "src/a ", "src/" + "x".repeat(300)]) {
    assert.equal(validCodePath(path), false, path);
  }
});

// Exercise the real simple, picker, preflight and submission controllers together.
// The synthetic bridge records every request and has no provider or real task.
function codeWizard(draft = validCustomDraft({ requirement: "Fix the counter." }), items = [codeNode], T = (key) => key) {
  const state = { items, paths: [], submitted: [], policyUnavailable: false, goalDraft: null };
  const ui = {
    T, render() {}, destroyed: false,
    bridge: { async api(path, options = {}) {
      state.paths.push(path);
      if (path === "/v1/delivery-profiles") return DELIVERY_PROFILES_CONTRACT;
      if (path.startsWith("/v1/projects/P9/nodes")) return { nodes: cloneJson(state.items) };
      if (path === "/v1/materials/resolve") return state.materials;
      if (path === "/v1/goal-drafts") return state.goalDraft;
      if (path === "/v1/tasks") {
        state.submitted.push(options.body);
        return { taskId: "local-task" };
      }
      throw new Error("Unexpected endpoint " + path);
    } },
  };
  const store = {
    draft, currentScope: () => ({ project: draft.projectId, actor: draft.actor }),
    currentPack: () => null, selectedPack: () => null, policyUnavailable: () => state.policyUnavailable,
    scheduleSave() {}, saveNow() {}, cancelSave() {},
  };
  const createState = createSubmissionState();
  const checks = createWizardPreflight({ ui, store, createState });
  const nodes = createNodePicker({ ui, store, checks, createState });
  nodes.recordProjectTools(items);
  const common = { ui, store, createState, checks, nodes, fields: { focusElement() {}, agentAssumptionsBlock: () => null } };
  const simple = createSimpleMode({
    ...common, compiler: { cancelCompilation() {} }, submitCreate: () => submission.submitCreate(),
    readAgentDraft: () => agent.agentDraftState,
  });
  const submission = createTaskSubmission({ ...common, simple });
  const agent = createAgentDraft({ ...common, simple });
  simple.restoreDelivery();
  simple.offerProjectDelivery(items);
  return { ...common, draft, simple, agent, state };
}

test("general workspace: simple mode plans and starts a generic code or analysis task", async () => {
  const checks = [
    {
      acceptanceId: "AGENTWORK", assertionCount: 1, summary: "The workspace changed",
      paths: [], targets: [{ kind: "workspace_rev", paths: [] }],
    },
    {
      acceptanceId: "ANALYSISDOC", assertionCount: 4, summary: "The analysis document is complete",
      paths: ["docs/analysis.md"],
      targets: [
        { kind: "file_exists", paths: ["docs/analysis.md"] },
        { kind: "material_citations", paths: ["docs/analysis.md"] },
        { kind: "markdown_sections", paths: ["docs/analysis.md"] },
        { kind: "path_scope", paths: ["docs/analysis.md"] },
      ],
    },
  ];
  const genericNode = {
    ...codeNode, nodeId: "N10", environment: { harness: "codex" }, acceptanceChecks: checks,
  };
  const goalDraft = {
    schemaVersion: "1", clauses: [], unresolvedQuestions: [], warnings: [],
    suggestedGoal: {
      instructionRef: "Create README.md.",
      allow: [{
        clauseId: "C-ALLOW-1", sourceRef: "requirement#chars:0-9", subject: "DEVELOPMENT",
        polarity: "ALLOW", objectRef: "path:README.md", action: "write", phase: "IMPLEMENT",
        conditions: [], exceptions: [],
      }],
      deny: [], acceptanceRefs: ["AC01"],
      sourceRefs: [{ ref: "requirement", locator: "chars:0-9" }],
    },
  };
  for (const delivery of ["code", "analysis"]) {
    const flow = codeWizard(validCustomDraft({ requirement: "Create README.md." }), [genericNode]);
    flow.simple.setDelivery(delivery);
    flow.state.goalDraft = goalDraft;
    await flow.simple.loadDeliveryProfiles();
    assert.equal((await flow.agent.runAgentDraft("codex")).ok, true, delivery);
    const expectedCheck = delivery === "analysis" ? "ANALYSISDOC" : "AGENTWORK";
    assert.deepEqual(flow.draft.goal.acceptanceRefs, [expectedCheck], delivery);
    if (delivery === "analysis") {
      assert.deepEqual(flow.draft.goal.allow.map((item) => item.objectRef), ["path:docs/analysis.md"]);
    } else {
      assert.deepEqual(flow.draft.goal.allow.map((item) => item.objectRef), ["path:README.md"]);
    }
    await flow.simple.runSimpleCreate();
    assert.equal(flow.state.submitted.length, 1, delivery);
    const body = flow.state.submitted[0];
    assert.equal(body.deliveryType, delivery);
    assert.deepEqual(body.goal.acceptanceRefs, [expectedCheck]);
    assert.equal(body.harness, "codex");
  }
});

test("general workspace: local path planning works without the AI draft endpoint", async () => {
  const checks = [
    {
      acceptanceId: "AGENTWORK", assertionCount: 1, summary: "The workspace changed",
      paths: [], targets: [{ kind: "workspace_rev", paths: [] }],
    },
    {
      acceptanceId: "ANALYSISDOC", assertionCount: 4, summary: "The analysis document is complete",
      paths: ["docs/analysis.md"],
      targets: [
        { kind: "file_exists", paths: ["docs/analysis.md"] },
        { kind: "material_citations", paths: ["docs/analysis.md"] },
        { kind: "markdown_sections", paths: ["docs/analysis.md"] },
        { kind: "path_scope", paths: ["docs/analysis.md"] },
      ],
    },
  ];
  const node = {
    ...codeNode, nodeId: "N10", environment: { harness: "codex" }, acceptanceChecks: checks,
    availableActions: ["read", "write"], workspace: { allowedModes: ["isolated_copy"] },
  };
  const flow = codeWizard(
    validCustomDraft({ requirement: "Implement the requested behavior." }),
    [node],
  );
  assert.equal(flow.draft.execution.harness, "codex");
  flow.state.items = [node];
  flow.simple.updateCodeScope("src/, app/lib/, README.md");
  assert.equal((await flow.agent.runLocalScopePlan("codex")).ok, true);
  assert.equal(flow.state.paths.includes("/v1/goal-drafts"), false);
  assert.equal(flow.draft.compiler.source, "agent-draft");
  assert.equal(flow.draft.compiler.local, true);
  assert.deepEqual(
    flow.draft.goal.allow.map((clause) => clause.objectRef),
    ["path:src/", "path:app/lib/", "path:README.md"],
  );
  assert.deepEqual(flow.draft.goal.acceptanceRefs, ["AGENTWORK"]);
  await flow.simple.runSimpleCreate();
  assert.equal(flow.state.submitted.length, 1);
  assert.equal(flow.state.submitted[0].deliveryType, "code");
  assert.equal(flow.state.submitted[0].harness, "codex");

  const invalid = codeWizard(
    validCustomDraft({ requirement: "Implement the requested behavior." }),
    [node],
  );
  invalid.state.items = [node];
  invalid.simple.updateCodeScope("src/../outside");
  assert.equal((await invalid.agent.runLocalScopePlan("codex")).ok, false);
  assert.match(invalid.agent.agentDraftState.error, /wizardLocalPlanPathInvalid/);
  assert.equal(invalid.state.submitted.length, 0);
});

test("mixed workspace: a tested code project can switch to generic AI tasks", async () => {
  const analysisCheck = {
    acceptanceId: "ANALYSISDOC", assertionCount: 4, summary: "The analysis document is complete",
    paths: ["docs/analysis.md"],
    targets: [
      { kind: "file_exists", paths: ["docs/analysis.md"] },
      { kind: "material_citations", paths: ["docs/analysis.md"] },
      { kind: "markdown_sections", paths: ["docs/analysis.md"] },
      { kind: "path_scope", paths: ["docs/analysis.md"] },
    ],
  };
  const checks = [
    {
      acceptanceId: "AGENTWORK", assertionCount: 1, summary: "The workspace changed",
      paths: [], targets: [{ kind: "workspace_rev", paths: [] }],
    },
    analysisCheck,
    moduleNode().acceptanceChecks[0],
  ];
  const mixedNode = {
    ...moduleNode(), nodeId: "N10", environment: { harness: "codex" }, acceptanceChecks: checks,
  };
  const flow = codeWizard(validCustomDraft({ requirement: "Update the counter." }), [mixedNode]);
  flow.simple.updateCodePath("app/lib/Counter.ts");
  assert.equal(flow.simple.codeTestsAvailable, true);
  assert.equal(flow.simple.generalCodeAvailable, true);
  assert.equal(flow.simple.analysisChecksAvailable, true);
  assert.equal(flow.simple.codeMode, "tests");

  assert.equal((await flow.agent.runAgentDraft("codex", "code")).ok, true);
  assert.deepEqual(flow.draft.goal.acceptanceRefs, ["CODEUNIT"]);
  assert.equal(flow.simple.codeTestsMode, true);
  assert.equal(flow.simple.simpleReviewReady(), true);

  flow.simple.setCodeMode("agent");
  assert.equal(flow.simple.codeMode, "agent");
  assert.equal(flow.simple.codeTestsMode, false);
  assert.equal(flow.simple.simpleReviewReady(), false);
  flow.state.goalDraft = {
    schemaVersion: "1", clauses: [], unresolvedQuestions: [], warnings: [],
    suggestedGoal: {
      instructionRef: "Update the counter and readme.",
      allow: [{
        clauseId: "C-ALLOW-1", sourceRef: "requirement#chars:0-9", subject: "DEVELOPMENT",
        polarity: "ALLOW", objectRef: "path:app/lib/Counter.ts", action: "write", phase: "IMPLEMENT",
        conditions: [], exceptions: [],
      }],
      deny: [], acceptanceRefs: ["CODEUNIT"],
      sourceRefs: [{ ref: "requirement", locator: "chars:0-9" }],
    },
  };
  await flow.simple.loadDeliveryProfiles();
  assert.equal((await flow.agent.runAgentDraft("codex")).ok, true);
  assert.deepEqual(flow.draft.goal.acceptanceRefs, ["AGENTWORK"]);
  await flow.simple.runSimpleCreate();
  const [body] = flow.state.submitted;
  assert.equal(body.deliveryType, "code");
  assert.deepEqual(body.goal.acceptanceRefs, ["AGENTWORK"]);
});

test("code plan: use the catalog default even with a file in the request and keep the tests protected", async () => {
  const draft = validCustomDraft({ requirement: "Fix app/lib/Counter.ts and keep app/spec/ unchanged." });
  const { simple, agent, state } = codeWizard(draft, [moduleNode()]);
  assert.ok((await agent.runAgentDraft("opencode", "code")).ok);
  assert.equal(draft.deliveryPreferences.path, "path:app/lib/");
  assert.equal(state.submitted.length, 0);
  await simple.runSimpleCreate();
  assert.equal(state.submitted.length, 1);
  const [body] = state.submitted;
  assert.deepEqual(body.goal.allow.map((item) => item.objectRef), ["path:app/lib/"]);
  assert.deepEqual(body.goal.deny.map((item) => item.objectRef), ["path:app/spec/"]);
  assert.deepEqual(body.goal.acceptanceRefs, ["CODEUNIT"]);
  assert.equal(body.workspaceMode, "isolated_copy");
});

test("code plan: show both roots, explicitly apply the file suggestion and explain regression limits", async () => {
  const saved = globalThis.document;
  const controls = [];
  globalThis.document = { createElement() {
    const node = {
      attrs: {}, append() {}, setAttribute(k, v) { this.attrs[k] = v; },
      getAttribute(k) { return this.attrs[k]; }, closest(selector) { return selector === "[data-action]" ? this : null; },
    };
    controls.push(node);
    return node;
  } };
  try {
    for (const locale of ["zh", "en"]) {
      const file = "app/lib/Counter.tsx";
      const flow = codeWizard(validCustomDraft({ requirement: "Fix " + file }), [moduleNode()], createTranslator(locale));
      const { ui, simple, agent, state } = flow;
      await simple.loadDeliveryProfiles();
      const events = {};
      ui.root = {
        addEventListener(name, handler) { events[name] = handler; }, contains: () => true,
        querySelector: (selector) => controls.find((n) => "#" + n.id === selector),
      };
      createWizardEvents({ ...flow, acceptance: { active: false } }).bindRoot();
      const render = () => {
        controls.length = 0;
        simple.renderSimple();
        return controls.map((n) => n.textContent).join(" ");
      };
      assert.match(render(), /app\/lib\/.*app\/spec\//);
      assert.equal(ui.root.querySelector("#wizardSimpleCodePath").value, "app/lib/");
      const button = ui.root.querySelector("#wizardUseCodeFile");
      assert.ok(button.textContent.includes(file));
      events.click({ target: button, preventDefault() {}, stopPropagation() {} });
      render();
      assert.equal(ui.root.querySelector("#wizardSimpleCodePath").value, file);
      assert.equal(ui.root.querySelector("#wizardUseCodeFile").attrs.hidden, "true");
      assert.ok((await agent.runAgentDraft("opencode", "code")).ok);
      const review = render();
      assert.match(review, /app\/spec\//);
      assert.match(review, locale === "zh" ? /回归.*差异.*边界/ : /regressions.*diff.*edge cases/);
      assert.doesNotMatch(review, /CODEUNIT|src\/|tests\/|\{tests\}/);
      await simple.runSimpleCreate();
      assert.equal(state.submitted[0].goal.allow[0].objectRef, "path:" + file);
    }
  } finally {
    if (saved === undefined) delete globalThis.document;
    else globalThis.document = saved;
  }
});

test("code plan: changing tools or losing the saved path needs a new in-scope choice", async () => {
  const flow = codeWizard(undefined, [moduleNode()]);
  flow.simple.updateCodePath("app/lib/Counter.ts");
  assert.ok((await flow.agent.runAgentDraft("opencode", "code")).ok);
  const saved = serializeDraft(flow.draft);
  for (const deliveryPreferences of [null, { type: "code", path: "" }]) {
    const resumed = codeWizard(restoreDraft({ ...saved, deliveryPreferences }), [moduleNode()]);
    assert.equal((await resumed.agent.runAgentDraft("opencode", "code")).ok, false);
  }
  flow.simple.editSimpleRequirement();
  flow.state.items = [{ ...moduleNode("api/src/", "api/spec/"), nodeId: "new", environment: { harness: "codex" } }];
  flow.nodes.recordProjectTools(flow.state.items);
  assert.equal((await flow.agent.runAgentDraft("codex", "code")).ok, false);
  flow.simple.updateCodePath("api/src/");
  assert.ok((await flow.agent.runAgentDraft("codex", "code")).ok);
  await flow.simple.runSimpleCreate();
  assert.equal(flow.state.submitted.length, 1);
  const [body] = flow.state.submitted;
  assert.equal(body.harness, "codex");
  assert.equal(body.goal.allow[0].objectRef, "path:api/src/");
  assert.equal(body.goal.deny[0].objectRef, "path:api/spec/");
});

test("code plan: stale drafts, changed checks and altered test protection never widen a grant", async () => {
  for (const path of ["", "src/", "app/lib2/main.py", "app/spec/", "app/lib/../spec/"]) {
    const saved = validCustomDraft({ deliveryPreferences: { type: "code", path: "path:" + path } });
    const { simple, agent, state } = codeWizard(restoreDraft(serializeDraft(saved)), [moduleNode()]);
    assert.equal(simple.validateDelivery().ok, false, path);
    assert.equal((await agent.runAgentDraft("opencode", "code")).ok, false);
    assert.equal(state.paths.length, 0);
  }
  for (const change of [
    ({ state }) => { state.items = [moduleNode("app/lib/", "spec/")]; },
    ({ state }) => { state.items = [moduleNode("other/", "spec/")]; },
    ({ state }) => { state.items = [moduleNode(), codeNode]; },
    ({ draft }) => { draft.goal.deny = []; },
    ({ draft }) => { draft.goal.deny[0].objectRef = "path:tests/"; },
    ({ draft }) => { draft.goal.deny[0].exceptions = ["except some tests"]; },
    ({ draft }) => { draft.goal.deny[0].conditions = ["only some tests"]; },
    ({ draft }) => { draft.goal.allow[0].action = "delete"; },
  ]) {
    const flow = codeWizard(undefined, [moduleNode()]);
    assert.ok((await flow.agent.runAgentDraft("opencode", "code")).ok);
    change(flow);
    await flow.simple.runSimpleCreate();
    await flow.simple.runSimpleCreate();
    assert.equal(flow.state.submitted.length, 0, String(change));
  }
});

test("code plan: no provider or task before confirmation, narrow write scope and preserve approval policy", async () => {
  const { draft, simple, agent, state } = codeWizard();
  draft.customMakerChecker = true;
  draft.requiredApprovals = 2;
  simple.setSimpleAuto(true);
  simple.updateCodePath("src/counter.py");
  assert.equal((await agent.runAgentDraft("opencode", "code")).ok, true);
  assert.equal(simple.simpleReviewReady(), true);
  assert.equal(simple.simpleAuto, false);
  assert.equal(draft.selectedNodeId, "local");
  assert.equal(state.paths.length, 2);
  assert.ok(state.paths.every((path) => path.startsWith("/v1/projects/P9/nodes")));
  assert.equal(draft.confirmCreate, false);
  simple.selectSimpleAcceptance();
  await simple.runSimpleCreate();
  assert.equal(state.submitted.length, 1);
  const [body] = state.submitted;
  assert.equal(body.harness, "opencode");
  assert.equal(body.deliveryType, "code");
  assert.equal(body.workspaceMode, "isolated_copy");
  assert.equal(body.developmentSession, undefined);
  assert.equal(body.expectedSessionVersion, undefined);
  assert.deepEqual(body.approvalPolicy, { makerChecker: true, requiredApprovals: 2 });
  assert.deepEqual(body.goal.allow.map((item) => item.objectRef), ["path:src/counter.py"]);
  assert.deepEqual(body.goal.deny.map((item) => item.objectRef), ["path:tests/"]);
  assert.deepEqual(body.goal.acceptanceRefs, ["CODEUNIT"]);
});

test("code plan: restore and edit without carrying references, excerpts, old permissions or consent", async () => {
  const { draft, simple, agent, state } = codeWizard();
  const original = draft.requirement;
  simple.updateCodePath("src/app/");
  simple.updateMaterialsText("docs/notes.md");
  state.materials = { materials: [{
    id: "material:0123456789abcdef", source: "docs/notes.md", excerpt: "example-only",
  }] };
  assert.ok((await agent.runAgentDraft("opencode", "code")).ok);
  assert.match(draft.goal.instructionRef, /example-only/);
  assert.equal(draft.goal.sourceRefs.length, 2);
  const saved = serializeDraft(draft);
  assert.equal(saved.requirement, original);
  assert.doesNotMatch(JSON.stringify(saved), /example-only|docs\/notes|material:0123456789abcdef/);
  const resumed = codeWizard(restoreDraft(saved), [codeNode,
    { ...codeNode, nodeId: "other", environment: { harness: "codex" } }]);
  await resumed.simple.runSimpleCreate();
  assert.equal(resumed.state.paths.length, 0);
  assert.ok((await resumed.agent.runAgentDraft("opencode", "code")).ok);
  assert.equal(resumed.draft.goal.allow[0].objectRef, "path:src/app/");
  assert.equal(resumed.draft.goal.sourceRefs.length, 1);
  resumed.simple.editSimpleRequirement();
  resumed.draft.requirement = "Update the display.";
  resumed.simple.updateCodePath("src/app/display.py");
  assert.ok((await resumed.agent.runAgentDraft("codex", "code")).ok);
  assert.equal(resumed.draft.goal.instructionRef, "Update the display.");
  assert.equal(resumed.draft.goal.allow[0].objectRef, "path:src/app/display.py");
  assert.equal(resumed.draft.execution.harness, "codex");
  assert.ok(resumed.state.paths.every((path) => path.startsWith("/v1/projects/P9/nodes")));
});

test("code plan: reject unsupported choices and out-of-date material responses", async () => {
  const { simple, agent, state, draft } = codeWizard(undefined, [
    codeNode, { ...codeNode, availableActions: ["read"], environment: { harness: "dsh" } },
  ]);
  assert.equal((await agent.runAgentDraft("dsh", "code")).ok, false);
  assert.equal((await agent.runAgentDraft("codex")).ok, false);
  draft.scenarioPackId = "dual-approval";
  assert.equal((await agent.runAgentDraft("opencode", "code")).ok, false);
  draft.scenarioPackId = "";
  simple.updateDevelopmentSession("old-session", true);
  assert.equal((await agent.runAgentDraft("opencode", "code")).ok, false);
  simple.updateDevelopmentSession("");
  simple.updateCodePath("tests/");
  assert.equal((await agent.runAgentDraft("opencode", "code")).ok, false);
  assert.equal(state.paths.length, 0);
  simple.updateCodePath("src/");
  simple.updateMaterialsText("docs/notes.md");
  let release;
  state.materials = new Promise((resolve) => { release = resolve; });
  const pending = agent.runAgentDraft("opencode", "code");
  simple.updateCodePath("src/other.py");
  release({ materials: [] });
  assert.equal((await pending).ok, false);
  assert.equal(simple.simpleReviewReady(), false);
  assert.deepEqual(state.paths, ["/v1/materials/resolve"]);
});

test("code plan: confirmation rechecks the selected worker, checks, policy and scope", async () => {
  for (const change of [
    ({ state }) => { state.items = [{ ...codeNode, availableActions: ["read"] }]; },
    ({ state }) => { state.items = [{ ...codeNode, nodeId: "another" }]; },
    ({ state }) => { state.items = [{ ...codeNode, acceptanceChecks: [] }]; },
    ({ state }) => { state.items = [{ ...codeNode, acceptanceCapabilities: { mode: "REQUIRED" } }]; },
    ({ state }) => { state.items = [{ ...codeNode, workspace: { allowedModes: ["git_worktree"] } }]; },
    ({ state }) => { state.policyUnavailable = true; },
    ({ draft }) => { draft.goal.allow[0].objectRef = "path:tests/"; },
    ({ draft }) => { draft.goal.acceptanceRefs = []; },
  ]) {
    const flow = codeWizard();
    assert.ok((await flow.agent.runAgentDraft("opencode", "code")).ok);
    assert.equal(flow.draft.selectedNodeId, "local");
    assert.equal(flow.draft.goal.allow[0].objectRef, "path:src/");
    change(flow);
    await flow.simple.runSimpleCreate();
    assert.equal(flow.state.submitted.length, 0, String(change));
  }
});

const confirmed = {
  sessionId: "iter-a", projectId: "P9", nodeId: "N10", branch: "sinan/iter-a",
  state: "ACTIVE", latestTaskState: "ACCEPTED", latestTaskId: "task-1",
  activeTaskId: null, baseCommit: "b".repeat(40), headCommit: "c".repeat(40),
};

function sessionHarness(api) {
  const harness = makeSimpleModeHarness({ api, draft: validCustomDraft() });
  harness.draft.projectId = "P9";
  harness.nodes.nodesState.items = ["N10", "N11"].map((nodeId) => ({
    nodeId, workspace: { supportsSessionVersion: true },
  }));
  return harness;
}

test("simple mode: an explicit version flows to creation and never persists as consent", async () => {
  const { simple, draft } = sessionHarness(async () => ({ items: [confirmed] }));
  await simple.loadDevelopmentSessions();
  simple.updateDevelopmentSession("iter-a");
  const expected = {
    latestTaskId: "task-1", baseCommit: "b".repeat(40), headCommit: "c".repeat(40),
  };
  const meta = simple.simpleExecutionMeta();
  assert.deepEqual(meta, { deliveryType: "code", developmentSession: "iter-a", expectedSessionVersion: expected });
  const request = buildCreateRequest(draft, { executionMeta: meta });
  assert.deepEqual(request.body.expectedSessionVersion, expected);
  assert.equal(simple.versionBlocked, false);
  simple.restoreDelivery();
  assert.equal(simple.versionBlocked, true);
  assert.deepEqual(simple.simpleExecutionMeta(), { deliveryType: "code" });
  simple.updateDevelopmentSession("unknown");
  assert.equal(simple.versionBlocked, true);
  simple.updateDevelopmentSession("");
  assert.equal(simple.versionBlocked, false);
  simple.setDelivery("analysis");
  simple.updateDevelopmentSession("iter-a");
  assert.deepEqual(simple.simpleExecutionMeta(), { deliveryType: "analysis" });
});

test("simple mode: the worker list excludes foreign sessions and blocks unsafe choices", async () => {
  const requested = [];
  const { simple } = sessionHarness(async (path) => {
    requested.push(path);
    const variant = (id, extra) => ({ ...confirmed, sessionId: id, branch: "sinan/" + id, ...extra });
    return { items: [
      confirmed, variant("other", { nodeId: "N11" }), variant("foreign", { projectId: "P2" }),
      variant("busy", { activeTaskId: "task-2" }), variant("partial", { headCommit: "abc" }),
      variant("blocked", { state: "NEEDS_SYNC" }), variant("done", { state: "CLOSED" }),
      variant("not valid", {}),
    ] };
  });
  await simple.loadDevelopmentSessions();
  assert.equal(requested[0], "/v1/projects/P9/development-sessions?limit=20&nodeId=N10");
  assert.deepEqual(simple.simpleSessions.map((item) => item.sessionId), ["iter-a", "busy", "partial", "blocked", "done"]);
  for (const id of ["busy", "partial", "blocked", "done", "foreign", "other"]) {
    simple.updateDevelopmentSession(id);
    assert.equal(simple.versionBlocked, true);
  }
  await simple.loadDevelopmentSessions();
  assert.equal(requested.length, 1);
  const noProject = makeSimpleModeHarness({ api: assert.fail });
  assert.equal((await noProject.simple.loadDevelopmentSessions()).status, "unavailable");
});

test("simple mode: older ids need a matching worker and explicit selection after lookup", async () => {
  const seen = [];
  const { simple } = sessionHarness(async (path) => {
    seen.push(path);
    if (path.includes("?")) return { items: [confirmed], hasMore: true };
    const id = path.split("/").at(-1);
    return { ...confirmed, sessionId: id, branch: "sinan/" + id, nodeId: id === "other" ? "N11" : "N10" };
  });
  await simple.loadDevelopmentSessions();
  await simple.lookupDevelopmentSession("a/../b");
  assert.equal(seen.length, 1);
  assert.equal(simple.versionBlocked, true);
  await simple.lookupDevelopmentSession("other");
  assert.equal(simple.simpleSessionsState.lookupError, true);
  assert.equal(simple.simpleSessions.length, 1);
  await simple.lookupDevelopmentSession("older");
  assert.equal(seen.at(-1), "/v1/projects/P9/development-sessions/older");
  assert.equal(simple.versionBlocked, true);
  simple.updateDevelopmentSession("older");
  assert.equal(simple.simpleExecutionMeta().developmentSession, "older");
});

test("simple mode: late and changed reports cannot silently rebind a version", async () => {
  let release;
  const delayed = new Promise((resolve) => { release = resolve; });
  let current = { ...confirmed, nodeId: "N11" };
  const { simple, draft } = sessionHarness(async (path) =>
    path.includes("N10") ? delayed : { items: [current] });
  const first = simple.loadDevelopmentSessions();
  draft.selectedNodeId = "N11";
  await simple.loadDevelopmentSessions();
  simple.updateDevelopmentSession("iter-a");
  release({ items: [{ ...confirmed, latestTaskId: "late" }] });
  await first;
  assert.equal(simple.simpleExecutionMeta().expectedSessionVersion.latestTaskId, "task-1");
  current = { ...current, latestTaskId: "newer" };
  await simple.loadDevelopmentSessions({ force: true });
  assert.equal(simple.versionBlocked, true);
  simple.updateDevelopmentSession("iter-a");
  assert.equal(simple.simpleExecutionMeta().expectedSessionVersion.latestTaskId, "newer");
  draft.selectedNodeId = "N10";
  assert.equal(simple.versionBlocked, true);
  assert.equal(simple.simpleSessions.length, 0);
});

let failed = 0;
for (const { name, fn } of tests) {
  try {
    await fn();
    console.log(`ok - ${name}`);
  } catch (error) {
    failed += 1;
    console.error(`not ok - ${name}`);
    console.error(error && error.stack ? error.stack : error);
  }
}
if (failed) {
  console.error(`\n${failed} wizard behaviour check(s) failed`);
  process.exit(1);
}
console.log(`\n${tests.length} wizard behaviour checks passed`);
